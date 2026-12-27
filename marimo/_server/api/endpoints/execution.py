# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING
from uuid import uuid4

import msgspec
from starlette.authentication import requires
from starlette.responses import JSONResponse, StreamingResponse

from marimo import _loggers
from marimo._messaging.input import InputReply
from marimo._runtime.commands import (
    DebugCellCommand,
    HTTPRequest,
    SetBreakpointsCommand,
    UpdateQueryParamsCommand,
    UpdateUIElementCommand,
)
from marimo._server.api.deps import AppState
from marimo._server.api.utils import (
    dispatch_control_request,
    enforce_consumer_capability,
    get_code_mode_credentials,
    parse_request,
)
from marimo._server.extensions.breakpoints import _generated as breakpoint_api
from marimo._server.host import notebook_api
from marimo._server.models.models import (
    BaseResponse,
    DebugCellRequest,
    ExecuteScratchpadRequest,
    InvokeFunctionRequest,
    KernelStatusResponse,
    ModelRequest,
    PdbInputReplyRequest,
    SetBreakpointsRequest,
    SuccessResponse,
)
from marimo._server.router import APIRouter
from marimo._server.sse import format_sse_event, wait_for_http_disconnect
from marimo._server.uvicorn_utils import close_uvicorn
from marimo._session.consumer_policy import (
    TakeoverDecision,
    can_take_over_editing,
)
from marimo._session.requests import (
    InstantiateNotebookRequest,
    UpdateQueryParamsRequest,
    UpdateUIElementValuesRequest,
)
from marimo._session.types import KernelState
from marimo._types.ids import ConsumerId
from marimo._utils.asyncio_utils import cancel_and_wait
from marimo._utils.http import HTTPException

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from starlette.requests import Request
    from starlette.responses import Response

LOGGER = _loggers.marimo_logger()

# Router for execution endpoints
router = APIRouter()

_LEGACY_PAIR_WARNING = """\
================================================================
MARIMO PAIR WARNING — execute-code.sh IS DEPRECATED

The marimo-pair tools now ship with the marimo CLI. Continue
working in this notebook with `marimo pair execute`.
Run `marimo pair execute --help` for usage.

Let this execution finish. The warning does not require a retry.

If your marimo-pair skill told you to use `execute-code.sh`,
tell the user their skill is out of date. Give them the command
that matches how they installed it.

  Installed with npx skills
    npx skills upgrade marimo-team/marimo-pair

  Installed as a Claude Code plugin
    claude plugin update marimo-pair@marimo-pair

  Installed from the Codex plugin marketplace
    codex plugin marketplace upgrade marimo-pair

If you're unsure which command applies, ask the user to open
https://marimo.io/pair, pick their agent, and follow "Update".
================================================================
"""


@router.post("/update_query_params")
@requires("read")
async def update_query_params(
    *,
    request: Request,
) -> BaseResponse:
    """
    parameters:
        - in: header
          name: Marimo-Session-Id
          schema:
            type: string
          required: true
    requestBody:
        content:
            application/json:
                schema:
                    $ref: "#/components/schemas/UpdateQueryParamsRequest"
    responses:
        200:
            description: Update query parameters
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/SuccessResponse"
    """
    app_state = AppState(request)
    body = await parse_request(request, cls=UpdateQueryParamsRequest)
    command = UpdateQueryParamsCommand(
        query_params=body.query_params,
        request=HTTPRequest.from_request(request),
    )
    enforce_consumer_capability(app_state, command)
    app_state.require_current_session().put_control_request(
        command,
        from_consumer_id=ConsumerId(app_state.require_current_session_id()),
    )

    return SuccessResponse()


@router.post("/set_ui_element_value")
@requires("read")
async def set_ui_element_values(
    *,
    request: Request,
) -> BaseResponse:
    """
    parameters:
        - in: header
          name: Marimo-Session-Id
          schema:
            type: string
          required: true
    requestBody:
        content:
            application/json:
                schema:
                    $ref: "#/components/schemas/UpdateUIElementValuesRequest"
    responses:
        200:
            description: Set UI element values
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/SuccessResponse"
    """
    app_state = AppState(request)
    body = await parse_request(request, cls=UpdateUIElementValuesRequest)
    command = UpdateUIElementCommand(
        object_ids=body.object_ids,
        values=body.values,
        token=str(uuid4()),
        request=HTTPRequest.from_request(request),
    )
    enforce_consumer_capability(app_state, command)
    app_state.require_current_session().put_control_request(
        command,
        from_consumer_id=ConsumerId(app_state.require_current_session_id()),
    )

    return SuccessResponse()


@router.post("/set_model_value")
@requires("read")
async def set_model_values(
    *,
    request: Request,
) -> BaseResponse:
    """
    parameters:
        - in: header
          name: Marimo-Session-Id
          schema:
            type: string
          required: true
    requestBody:
        content:
            application/json:
                schema:
                    $ref: "#/components/schemas/ModelRequest"
    responses:
        200:
            description: Set model value
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/SuccessResponse"
    """
    return await dispatch_control_request(request, ModelRequest)


@router.post("/function_call")
@requires("read")
async def function_call(
    *,
    request: Request,
) -> BaseResponse:
    """
    parameters:
        - in: header
          name: Marimo-Session-Id
          schema:
            type: string
          required: true
    requestBody:
        content:
            application/json:
                schema:
                    $ref: "#/components/schemas/InvokeFunctionRequest"
    responses:
        200:
            description: Invoke an RPC
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/SuccessResponse"
    """
    return await dispatch_control_request(request, InvokeFunctionRequest)


@router.get("/status")
@requires("edit")
async def kernel_status(
    *,
    request: Request,
) -> KernelStatusResponse:
    """
    parameters:
        - in: header
          name: Marimo-Session-Id
          schema:
            type: string
          required: true
    responses:
        200:
            description: Report whether the kernel is currently executing.
                `running` means at least one cell is queued or running;
                `idle` means the kernel is alive but not executing; `stopped`
                means the kernel process is not running.
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/KernelStatusResponse"
    """
    app_state = AppState(request)
    session = app_state.require_current_session()

    if session.kernel_state() in (
        KernelState.STOPPED,
        KernelState.NOT_STARTED,
    ):
        return KernelStatusResponse(state="stopped")

    is_running = any(
        notification.status in ("queued", "running")
        for notification in session.session_view.cell_notifications.values()
    )
    return KernelStatusResponse(state="running" if is_running else "idle")


@router.post("/execute", include_in_schema=False)
@requires("edit")
async def execute_code(
    *,
    request: Request,
) -> StreamingResponse:
    """
    requestBody:
        content:
            application/json:
                schema:
                    $ref: "#/components/schemas/ExecuteScratchpadRequest"
    responses:
        200:
            description: Execute code in the kernel, streaming results as SSE.
            content:
                text/event-stream:
                    schema:
                        type: string
    """
    from marimo._runtime.commands import ExecuteScratchpadCommand
    from marimo._server.scratchpad import (
        ScratchCellListener,
        build_done_event,
        build_scratchpad_request,
        snapshot_for_scratchpad,
    )

    app_state = AppState(request)
    body = await parse_request(request, cls=ExecuteScratchpadRequest)
    session = app_state.require_current_session_with_stable_id(
        allow_notebook_id=True
    )

    # Register cells into the graph without executing them so that
    # code_mode's run_cell can resolve dependencies. The kernel
    # no-ops if already instantiated.
    session.instantiate(
        InstantiateNotebookRequest(object_ids=[], values=[], auto_run=False),
        http_request=HTTPRequest.from_request(request),
    )

    async def sse_generator() -> AsyncGenerator[str, None]:
        interrupt_sent = False

        def interrupt_once() -> None:
            # The disconnect watcher and the response cancellation can
            # both observe one client disconnect. The kernel must get
            # one interrupt. Both callers run on the event-loop thread,
            # so a plain flag is enough.
            nonlocal interrupt_sent
            if interrupt_sent:
                return
            interrupt_sent = True
            session.try_interrupt()

        async def watch_disconnect() -> None:
            await wait_for_http_disconnect(request)
            interrupt_once()

        disconnect_task = asyncio.create_task(watch_disconnect())
        # Correlation ID: tags both the scratchpad command and the
        # listener so we wait for *our* completion and ignore
        # `CompletedRun` events from other commands on this session
        # (e.g. the `session.instantiate` call above, or concurrent
        # browser activity).
        run_id = str(uuid4())
        try:
            listener = ScratchCellListener(run_id=run_id)
            # Ensure we take a lock on the scratchpad before scoping the
            # listener. See #10035.
            async with session.scratchpad_lock:
                with session.scoped(listener):
                    server_url, auth_token = get_code_mode_credentials(
                        app_state, request
                    )
                    http_req = build_scratchpad_request(
                        session,
                        request,
                        server_url=server_url,
                        auth_token=auth_token,
                    )
                    notebook_cells, cell_outputs = snapshot_for_scratchpad(
                        session
                    )
                    session.put_control_request(
                        ExecuteScratchpadCommand(
                            code=body.code,
                            request=http_req,
                            notebook_cells=notebook_cells,
                            cell_outputs=cell_outputs,
                            run_id=run_id,
                        ),
                        from_consumer_id=None,
                    )
                    if (
                        "Marimo-Client" not in request.headers
                        and app_state.get_current_session_id() is not None
                        and request.headers.get("user-agent", "").startswith(
                            "curl/"
                        )
                    ):
                        yield format_sse_event(
                            json.dumps({"data": _LEGACY_PAIR_WARNING}),
                            event="stderr",
                        )
                    async for event in listener.stream():
                        yield event

                yield build_done_event(session, listener)
        except asyncio.CancelledError:
            # On ASGI spec < 2.4 (uvicorn), Starlette cancels this
            # generator when the client disconnects. On spec >= 2.4 it
            # does not, and only the watcher fires. Interrupt here too
            # so both server kinds stop the kernel.
            interrupt_once()
            raise
        finally:
            await cancel_and_wait(disconnect_task)

    return StreamingResponse(sse_generator(), media_type="text/event-stream")


@router.post("/scratchpad/run")
@requires("edit")
async def run_scratchpad(
    *,
    request: Request,
) -> BaseResponse:
    """
    parameters:
        - in: header
          name: Marimo-Session-Id
          schema:
            type: string
          required: true
    requestBody:
        content:
            application/json:
                schema:
                    $ref: "#/components/schemas/ExecuteScratchpadRequest"
    responses:
        200:
            description: Run the scratchpad
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/SuccessResponse"
    """
    return await dispatch_control_request(request, ExecuteScratchpadRequest)


@router.post("/pdb/pm")
@requires("edit")
async def run_post_mortem(
    *,
    request: Request,
) -> BaseResponse:
    """
    parameters:
        - in: header
          name: Marimo-Session-Id
          schema:
            type: string
          required: true
    requestBody:
        content:
            application/json:
                schema:
                    $ref: "#/components/schemas/DebugCellRequest"
    responses:
        200:
            description: Open the debugger for a failed cell.
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/SuccessResponse"
    """
    return await dispatch_control_request(request, DebugCellRequest)


@router.post("/pdb/reply")
@requires("edit")
async def reply_pdb(*, request: Request) -> BaseResponse:
    """
    parameters:
        - in: header
          name: Marimo-Session-Id
          schema:
            type: string
          required: true
    requestBody:
        content:
            application/json:
                schema:
                    $ref: "#/components/schemas/PdbInputReplyRequest"
    responses:
        200:
            description: Accepted the command for the pending debugger prompt.
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/SuccessResponse"
        409:
            description: This debugger prompt is no longer pending.
    """
    state = AppState(request)
    body = await parse_request(request, cls=PdbInputReplyRequest)
    enforce_consumer_capability(state, DebugCellCommand)
    session = state.require_current_session()
    prompt = session.session_view.pending_pdb_input
    if (
        prompt is None
        or prompt.cell_id != body.cell_id
        or prompt.input_id != body.input_id
        or session.kernel_state() != KernelState.RUNNING
    ):
        raise HTTPException(409, "This debugger prompt is no longer pending.")
    session.reply_input(InputReply(body.input_id, body.value))
    session.session_view.pending_pdb_input = None
    return SuccessResponse()


@router.post("/pdb/breakpoints")
@requires("edit")
async def set_breakpoints(
    *,
    request: Request,
) -> BaseResponse | Response:
    """
    deprecated: true
    description: Use the notebook.extensions.breakpoints.replace operation.
    parameters:
        - in: header
          name: Marimo-Session-Id
          schema:
            type: string
          required: true
    requestBody:
        content:
            application/json:
                schema:
                    $ref: "#/components/schemas/SetBreakpointsRequest"
    responses:
        200:
            description: Set the live debugger's breakpoints for the session.
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/SuccessResponse"
    """
    state = AppState(request)
    body = await parse_request(request, cls=SetBreakpointsRequest)
    enforce_consumer_capability(state, SetBreakpointsCommand)
    try:
        replacement = msgspec.convert(
            {"cells": body.breakpoints},
            type=breakpoint_api.ReplaceBreakpointsRequest,
        )
    except msgspec.ValidationError as exc:
        return notebook_api.problem("invalid-request", str(exc))

    host = state.host_context
    notebook = state.notebook_for_session(state.require_current_session())
    if notebook is None or host is None:
        return await dispatch_control_request(
            request, SetBreakpointsCommand(breakpoints=body.breakpoints)
        )
    call = breakpoint_api.Replace.Call(
        params=breakpoint_api.Replace.Params(notebook_id=notebook.id),
        headers=breakpoint_api.Replace.Headers(idempotency_key=str(uuid4())),
        body=replacement,
    )
    response = await notebook_api.serve_extension(call, host)
    return response if response.status_code >= 400 else SuccessResponse()


@router.post("/restart_session")
@requires("edit")
async def restart_session(
    *,
    request: Request,
) -> BaseResponse:
    """
    parameters:
        - in: header
          name: Marimo-Session-Id
          schema:
            type: string
          required: true
    responses:
        200:
            description: Restart the current session without affecting other sessions.
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/SuccessResponse"
    """
    app_state = AppState(request)
    session_manager = app_state.session_manager

    # This just closes the session, and the frontend will
    # do a full reload, which will restart the session.
    session_id = app_state.require_current_session_id()
    app_state.require_current_session()
    session_manager.close_session(session_id)
    return SuccessResponse()


@router.post("/shutdown")
@requires("edit")
async def shutdown(
    *,
    request: Request,
) -> BaseResponse:
    """
    parameters:
        - in: header
          name: Marimo-Session-Id
          schema:
            type: string
          required: false
    responses:
        200:
            description: Shutdown the kernel
            content:
                application/json:
                    schema:
                        $ref: "#/components/schemas/SuccessResponse"
    """
    LOGGER.debug("Received shutdown request")
    app_state = AppState(request)
    session_manager = app_state.session_manager
    workspace = session_manager.workspace

    async def shutdown_server() -> None:
        await app_state.session_manager.shutdown()
        close_uvicorn(app_state.server)

    # If we are only operating on a single file (new or explicit file),
    # and there are no other sessions (user may have opened another notebook
    # from the file explorer) then we should shutdown the whole server
    key = workspace.get_unique_file_key()
    if key and len(session_manager.sessions) <= 1:
        await shutdown_server()
        return SuccessResponse()

    # Otherwise, get the session
    session_id = app_state.get_current_session_id()
    if not session_id:
        await shutdown_server()
        return SuccessResponse()

    was_shutdown = session_manager.close_session(session_id)
    if not was_shutdown:
        await shutdown_server()

    return SuccessResponse()


@router.post("/takeover")
@requires("edit")
async def takeover_endpoint(
    *,
    request: Request,
) -> JSONResponse:
    """
    parameters:
        - in: header
          name: Marimo-Session-Id
          schema:
            type: string
          required: true
    responses:
        200:
            description: Successfully closed existing sessions
            content:
                application/json:
                    schema:
                        type: object
                        properties:
                            status:
                                type: string
    """
    app_state = AppState(request)

    session_id = app_state.get_current_session_id()
    if session_id is None:
        LOGGER.error("Missing Marimo-Session-Id header")
        return JSONResponse(
            status_code=400,
            content={"error": "Cannot take over session."},
        )
    caller_id = ConsumerId(session_id)

    session = app_state.get_current_session()
    if not session:
        LOGGER.error("No current session found")
        return JSONResponse(
            status_code=400,
            content={"error": "Cannot take over session."},
        )

    caller = session.room.get_consumer(caller_id)
    if not caller:
        LOGGER.error("No consumer found for caller ID %s", caller_id)
        return JSONResponse(
            status_code=400,
            content={"error": "Cannot take over session."},
        )

    takeover_decision = can_take_over_editing(session, caller_id)
    if takeover_decision != TakeoverDecision.ALLOW:
        LOGGER.debug("Takeover denied by policy for consumer %s", caller_id)
        return JSONResponse(
            status_code=403,
            content={"error": "Not allowed to take over session."},
        )

    session.room.promote_consumer_to_main(caller)

    return JSONResponse(status_code=200, content={"status": "ok"})
