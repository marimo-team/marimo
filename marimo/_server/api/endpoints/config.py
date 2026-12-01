# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING, cast

from starlette.authentication import requires
from starlette.background import BackgroundTask
from starlette.responses import JSONResponse

from marimo import _loggers
from marimo._config.config import PartialMarimoConfig
from marimo._config.config_schema import MarimoConfig
from marimo._config.models import (
    ConfigurationError,
    ConfigurationErrorResponse,
    ConfigurationIssue,
    ConfigurationResponse,
)
from marimo._config.resolver import config_paths
from marimo._config.schema_utils import config_leaf_types
from marimo._config.service import (
    ConfigurationException,
    ConfigurationService,
    configuration_result,
    decode_configuration_update,
)
from marimo._dependencies.dependencies import DependencyManager
from marimo._messaging.msgspec_encoder import asdict
from marimo._messaging.notification import MissingPackageAlertNotification
from marimo._runtime.commands import UpdateUserConfigCommand
from marimo._runtime.packages.utils import is_python_isolated
from marimo._server.ai.mcp.config import is_mcp_config_empty
from marimo._server.api.deps import AppState
from marimo._server.api.utils import (
    enforce_consumer_capability,
    parse_request,
)
from marimo._server.lsp import any_lsp_server_running
from marimo._server.models.models import (
    SaveUserConfigurationRequest,
    SuccessResponse,
)
from marimo._server.router import APIRouter
from marimo._session import send_message_to_consumer
from marimo._types.ids import ConsumerId
from marimo._utils.http import HTTPException

if TYPE_CHECKING:
    from starlette.requests import Request

LOGGER = _loggers.marimo_logger()

# Router for config endpoints
router = APIRouter()
configuration_router = APIRouter()


def _configuration_response(
    result: ConfigurationResponse | ConfigurationErrorResponse,
) -> JSONResponse:
    statuses = {
        "invalid_request": 400,
        "unknown_source": 404,
        "read_only_source": 403,
        "permission_denied": 403,
        "validation_error": 422,
        "unsupported_value": 422,
        "persistence_error": 500,
    }
    return JSONResponse(
        result.to_dict()
        if isinstance(result, ConfigurationResponse)
        else asdict(result),
        status_code=statuses[result.error.code]
        if isinstance(result, ConfigurationErrorResponse)
        else 200,
    )


@configuration_router.get("/api/configuration")
@requires("edit")
async def read_configuration(*, request: Request) -> JSONResponse:
    """
    parameters:
        - in: query
          name: sourceId
          schema:
            type: string
          required: false
        - in: header
          name: Marimo-Session-Id
          schema:
            type: string
          required: false
    responses:
        200:
            description: Effective configuration and the selected source's explicit values.
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/ConfigurationResponse"
        404:
            description: Unknown configuration source.
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/ConfigurationErrorResponse"
    """
    state = AppState(request)
    session = state.get_current_session()
    service = ConfigurationService(
        session.config_manager
        if session is not None
        else state.config_manager,
        writable=_can_update_configuration(state),
    )
    return _configuration_response(
        configuration_result(
            lambda: service.read(request.query_params.get("sourceId", "user"))
        )
    )


@configuration_router.post("/api/configuration")
@requires("edit")
async def update_configuration(*, request: Request) -> JSONResponse:
    """
    parameters:
        - in: header
          name: Marimo-Session-Id
          schema:
            type: string
          required: false
    requestBody:
        required: true
        content:
            application/json:
                schema:
                    $ref: "#/components/schemas/UpdateConfigurationRequest"
    responses:
        200:
            description: Persisted configuration; activation failures are returned as warnings.
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/ConfigurationResponse"
        400:
            description: Invalid request.
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/ConfigurationErrorResponse"
        403:
            description: Configuration source is read-only.
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/ConfigurationErrorResponse"
        404:
            description: Unknown configuration source.
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/ConfigurationErrorResponse"
        422:
            description: Configuration was not changed because validation failed.
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/ConfigurationErrorResponse"
        500:
            description: Configuration could not be persisted.
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/ConfigurationErrorResponse"
    """
    state = AppState(request)
    session = state.get_current_session()
    if session is not None:
        try:
            enforce_consumer_capability(state, UpdateUserConfigCommand)
        except HTTPException:
            return _configuration_response(
                ConfigurationErrorResponse(
                    error=ConfigurationError(
                        code="permission_denied",
                        message="This connection cannot update configuration.",
                    )
                )
            )
    manager = (
        session.config_manager if session is not None else state.config_manager
    )
    service = ConfigurationService(manager)
    try:
        body = decode_configuration_update(await request.body())
    except ConfigurationException as error:
        return _configuration_response(
            ConfigurationErrorResponse(error=error.error)
        )
    result = configuration_result(lambda: service.update(body))
    if isinstance(result, ConfigurationResponse) and body.changes:
        try:
            config = manager.get_config(hide_secrets=False)
            if session is not None:
                session.put_control_request(
                    UpdateUserConfigCommand(
                        config.to_dict(),
                        edited_paths=tuple(
                            change.path for change in body.changes
                        ),
                    ),
                    from_consumer_id=ConsumerId(
                        state.require_current_session_id()
                    ),
                )
            await _reconfigure_services(state, config, raise_errors=True)
        except Exception:
            LOGGER.exception("Configuration was saved, but activation failed")
            result.warnings.append(
                ConfigurationIssue(
                    path=(),
                    message="Configuration was saved, but could not be fully activated.",
                )
            )
    return _configuration_response(result)


@router.post("/save_user_config")
@requires("edit")
async def save_user_config(
    *,
    request: Request,
) -> JSONResponse:
    """
    parameters:
        - in: header
          name: Marimo-Session-Id
          schema:
            type: string
          required: false
    requestBody:
        content:
            application/json:
                schema:
                    $ref: "#/components/schemas/SaveUserConfigurationRequest"
    responses:
        200:
            description: Update the user config on disk and in the kernel. Only allowed in edit mode.
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/SuccessResponse"
    """
    app_state = AppState(request)
    session = app_state.get_current_session()
    # Allow unknown keys to handle backward/forward compatibility
    body = await parse_request(
        request, cls=SaveUserConfigurationRequest, allow_unknown_keys=True
    )
    # Refuse read-only connections before writing anything to disk.
    if session is not None:
        enforce_consumer_capability(
            app_state,
            UpdateUserConfigCommand(body.config),
        )

    # TODO: we may want to validate deep-partial here, but validating with PartialMarimoConfig it too strict
    # so we just cast to PartialMarimoConfig
    app_state.config_manager.save_config(
        cast(PartialMarimoConfig, body.config)
    )
    config_manager = (
        session.config_manager
        if session is not None
        else app_state.config_manager
    )
    config = config_manager.get_config(hide_secrets=False)

    background_task = BackgroundTask(_reconfigure_services, app_state, config)

    # Update the kernel's view of the config
    # Session could be None if the user is on the home page
    if session is not None:
        session.put_control_request(
            UpdateUserConfigCommand(
                config.to_dict(),
                edited_paths=tuple(
                    config_paths(
                        body.config,
                        leaf_paths=frozenset(config_leaf_types(MarimoConfig)),
                    )
                ),
            ),
            from_consumer_id=ConsumerId(
                app_state.require_current_session_id()
            ),
        )

    return JSONResponse(
        content=asdict(SuccessResponse()),
        background=background_task,
    )


async def _reconfigure_services(
    app_state: AppState, config: MarimoConfig, *, raise_errors: bool = False
) -> None:
    session_id = app_state.get_current_session_id()
    session = app_state.get_current_session()
    # Update the server's view of the config
    if any_lsp_server_running(config):
        LOGGER.debug("Starting language servers")
        await app_state.session_manager.start_lsp_server()

    # Reconfigure MCP servers if config changed
    mcp_config = config.mcp

    # Handle missing MCP dependencies
    if not is_mcp_config_empty(mcp_config) and not DependencyManager.mcp.has():
        # If we're in an edit session, send an package installation request
        if session_id is not None and session is not None:
            send_message_to_consumer(
                session=session,
                operation=MissingPackageAlertNotification(
                    packages=["mcp"],
                    isolated=is_python_isolated(),
                ),
                consumer_id=ConsumerId(session_id),
            )

    try:
        from marimo._server.ai.mcp import get_mcp_client

        if mcp_config and not is_mcp_config_empty(mcp_config):
            LOGGER.debug("Reconfiguring MCP servers with updated config")
            mcp_client = get_mcp_client()
            await mcp_client.configure(mcp_config)
            LOGGER.info(
                f"MCP servers reconfigured: {list(mcp_client.servers.keys())}"
            )
    except Exception as e:
        LOGGER.warning(f"Failed to reconfigure MCP servers: {e}")
        if raise_errors:
            raise


def _can_update_configuration(state: AppState) -> bool:
    if state.get_current_session() is None:
        return True
    try:
        enforce_consumer_capability(state, UpdateUserConfigCommand)
    except HTTPException:
        return False
    return True
