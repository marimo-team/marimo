# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import importlib.util
import sys
from typing import TYPE_CHECKING, Any

import msgspec
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

from marimo import _loggers
from marimo._dependencies.errors import (
    DependencyNotFoundError,
    ManyModulesNotFoundError,
)
from marimo._messaging.notification import MissingPackageAlertNotification
from marimo._runtime.packages.module_name_to_pypi_name import (
    module_name_to_pypi_name,
)
from marimo._runtime.packages.utils import is_python_isolated
from marimo._server.api.deps import AppState
from marimo._session import send_message_to_consumer
from marimo._session.model import SessionMode
from marimo._types.ids import ConsumerId
from marimo._utils.http import (
    HTTPException as MarimoHTTPException,
    is_client_error,
)

if TYPE_CHECKING:
    from starlette.requests import Request

LOGGER = _loggers.marimo_logger()


def _is_api_request(request: Request) -> bool:
    """Check if the request is an API request (not a page navigation)."""
    # Check path
    path = request.scope.get("path", "")
    if path.startswith("/api/"):
        return True

    # Check Accept header for application/json (case-insensitive)
    accept = request.headers.get("accept", "")
    return "application/json" in accept.lower()


def _packages_for_module_error(error: ModuleNotFoundError) -> list[str]:
    """Map a server-side `ModuleNotFoundError` to packages worth installing."""
    name = error.name
    if not name:
        return []
    pypi_names = module_name_to_pypi_name()
    if isinstance(error, DependencyNotFoundError):
        return [pypi_names.get(name, name)]

    top_level = name.partition(".")[0]
    if top_level == name:
        return [pypi_names.get(name, name)]

    parent = sys.modules.get(top_level)
    spec = (
        getattr(parent, "__spec__", None)
        if parent is not None
        else importlib.util.find_spec(top_level)
    )
    if parent is None and spec is None:
        return [pypi_names.get(top_level, top_level)]
    if spec is not None and spec.origin is None:
        # Namespace packages like `google` span many distributions; pip and
        # uv resolve the dotted name (`google.genai` -> `google-genai`).
        return [name]
    # A missing submodule of an installed package means incompatible
    # installed versions; installing the submodule's name can't fix it.
    return []


# Convert exceptions to JSON responses
# In the case of a ModuleNotFoundError, we try to send a MissingPackageAlert to the client
# to install the missing package
async def handle_error(request: Request, response: Any) -> Any:
    if isinstance(response, HTTPException):
        # Turn 403s into 401s to collect auth
        if response.status_code == 403:
            # Only include WWW-Authenticate header for page requests,
            # not API requests. The WWW-Authenticate header triggers
            # browser Basic Auth popup, which is undesirable for API calls.
            headers = (
                None
                if _is_api_request(request)
                else {"WWW-Authenticate": "Basic"}
            )
            return JSONResponse(
                status_code=401,
                content={"detail": "Authorization header required"},
                headers=headers,
            )
        return JSONResponse(
            {"detail": response.detail},
            status_code=response.status_code,
            headers=response.headers,
        )
    if isinstance(response, MarimoHTTPException):
        # Log server errors
        if not is_client_error(response.status_code):
            LOGGER.error(response)
        return JSONResponse(
            {"detail": response.detail},
            status_code=response.status_code,
        )
    if isinstance(response, (ModuleNotFoundError, ManyModulesNotFoundError)):
        LOGGER.warning(response.msg)  # print to terminal
        try:
            app_state = AppState(request)
            session_id = app_state.get_current_session_id()
            session = app_state.get_current_session()
            # If we're in an edit session, send an package installation request
            if (
                session_id is not None
                and session is not None
                and app_state.mode == SessionMode.EDIT
            ):
                if isinstance(response, ManyModulesNotFoundError):
                    packages = response.package_names
                    source = response.source
                else:
                    packages = _packages_for_module_error(response)
                    source = "server"
                    if not packages:
                        return JSONResponse(
                            {"detail": str(response)}, status_code=500
                        )
                # TODO(dmadisetti): Consider checking if the server is in a virtual environment
                # and if so, set isolated to False.
                isolated = True if source == "server" else is_python_isolated()
                send_message_to_consumer(
                    session=session,
                    operation=MissingPackageAlertNotification(
                        packages=packages,
                        isolated=isolated,
                        source=source,
                    ),
                    consumer_id=ConsumerId(session_id),
                )
            return JSONResponse({"detail": str(response)}, status_code=500)
        except Exception as e:
            LOGGER.warning(f"Failed to send missing package alert: {e}")
    if isinstance(response, msgspec.ValidationError):
        return JSONResponse({"detail": str(response)}, status_code=400)
    if isinstance(response, NotImplementedError):
        return JSONResponse({"detail": "Not supported"}, status_code=501)
    if isinstance(response, TypeError):
        return JSONResponse({"detail": str(response)}, status_code=500)
    if isinstance(response, Exception):
        return JSONResponse({"detail": str(response)}, status_code=500)
    return response
