# Copyright 2026 Marimo. All rights reserved.
"""HTTP routes for notebooks, runtimes, runs, and event streams."""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, contextmanager
from typing import TYPE_CHECKING

import msgspec
from anyio import create_task_group
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route, Router, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from marimo import _loggers
from marimo._core import protocol
from marimo._core.errors import (
    Conflict,
    NotFound,
)
from marimo._server.api.auth import validate_auth
from marimo._server.api.deps import AppState, AppStateBase
from marimo._server.api.endpoints.ws.ws_connection_validator import (
    ConnectionRejection,
    parse_connection_params,
)
from marimo._server.host import (
    ATTACHMENT_IDENTITY,
    ATTACHMENT_KIND,
    ATTACHMENT_NAME,
    HOST_API_PATH,
    stream_options,
)
from marimo._server.host.events import serialize_event, serialize_sse_event
from marimo._server.host.notebook_api import (
    _context,
    editor_notebook_routes,
    operation_routes,
    problem,
)
from marimo._server.host.session import SessionEventStream
from marimo._server.sse import SSE_HEADERS
from marimo._utils.asyncio_utils import AsyncQueueReader

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator

    from anyio import CancelScope
    from starlette.requests import HTTPConnection, Request
    from starlette.routing import BaseRoute
    from starlette.types import Receive, Scope, Send

    from marimo._core.notebook import Notebook
    from marimo._core.stream import RoutedEvent
    from marimo._server.host.bridge import SessionBridge
    from marimo._server.host.context import HostContext

LOGGER = _loggers.marimo_logger()


_ATTACHMENT_HEADERS = {
    "identity": ATTACHMENT_IDENTITY,
    "kind": ATTACHMENT_KIND,
    "name": ATTACHMENT_NAME,
}
"""Attachment fields and the request headers that supply them."""

PING = b": ping\n\n"
PING_SECONDS = 15.0


def build_app() -> Router:
    """Build the host API router."""
    routes = [
        Route("/events", _events, methods=["GET"]),
        Route(
            "/notebooks/{notebook_id}/events",
            _notebook_events,
            methods=["GET"],
        ),
        WebSocketRoute(
            "/notebooks/{notebook_id}/events/ws", _notebook_events_ws
        ),
        *operation_routes(),
    ]
    for route in routes:
        # Starlette implies HEAD for every GET route, but a HEAD here would
        # open a real stream and attach a client nobody can see.
        if isinstance(route, Route) and route.methods == {"GET", "HEAD"}:
            route.methods = {"GET"}
    return Router(
        routes=routes,
        default=_not_found,
        # Clients never follow redirects, so a trailing slash is a miss.
        redirect_slashes=False,
    )


async def _not_found(scope, receive, send) -> None:  # type: ignore[no-untyped-def]
    if scope["type"] == "websocket":
        await WebSocket(scope, receive, send).close(
            code=1008, reason="No such route"
        )
        return
    await problem("not-found", "No such route")(scope, receive, send)


async def _notebook(request: HTTPConnection) -> Notebook:
    return await _context(request).bridge.host.notebook(
        request.path_params["notebook_id"]
    )


# ---- streams -------------------------------------------------------------------


async def _events(request: Request) -> Response:
    """Stream catalog snapshots and updates.

    `Last-Event-ID` resumes from a cursor. `kinds` filters event kinds.
    """
    context = _context(request)
    cursor = _cursor(request)
    if isinstance(cursor, Response):
        return cursor
    kinds = _kinds(request)
    if isinstance(kinds, Response):
        return kinds
    # Refresh on connection because the catalog has no directory watcher.
    await context.bridge.refresh()
    return _stream(context, cursor, kinds, notebook_id=None)


async def _notebook_events(request: Request) -> Response:
    """Stream notebook events, attaching the client until disconnect."""
    context = _context(request)
    try:
        notebook = await _notebook(request)
    except NotFound as e:
        return problem("not-found", str(e))
    except Conflict as e:
        return problem("conflict", str(e))
    cursor = _cursor(request)
    if isinstance(cursor, Response):
        return cursor
    kinds = _kinds(request)
    if isinstance(kinds, Response):
        return kinds
    run_id = request.query_params.get("run_id")
    if run_id == "":
        return problem("invalid-request", "run_id must not be empty")
    try:
        attachment = notebook.attach(
            identity=request.headers.get(ATTACHMENT_IDENTITY),
            kind=request.headers.get(ATTACHMENT_KIND),
            name=request.headers.get(ATTACHMENT_NAME),
        )
    except msgspec.ValidationError as e:
        return problem("invalid-request", _attachment_problem(e))
    return _stream(
        context,
        cursor,
        kinds,
        notebook_id=notebook.id,
        run_id=run_id,
        on_close=lambda: notebook.detach(attachment.id),
    )


def editor_routes(base_url: str = "") -> list[BaseRoute]:
    """Expose the notebook event socket and operations to the editor."""
    prefix = f"{base_url}{HOST_API_PATH}"
    return [
        WebSocketRoute(
            f"{prefix}/notebooks/{{notebook_id}}/events/ws", _editor_events_ws
        ),
        *editor_notebook_routes(prefix),
    ]


async def _editor_events_ws(websocket: WebSocket) -> None:
    state = AppStateBase.from_app(websocket.app)
    if state.enable_auth and not validate_auth(websocket):
        await websocket.close(
            code=1008, reason="Editor authentication required"
        )
        return
    # TODO: Move editor lifecycle and recipient routing to host attachments so
    # event subscriptions no longer need the legacy session_id.
    if "session_id" not in websocket.query_params:
        await _notebook_events_ws(websocket)
        return

    if "run_id" in websocket.query_params:
        await websocket.close(
            code=1008,
            reason="Editor sessions do not support run_id filtering",
        )
        return

    cursor = _cursor(websocket)
    if isinstance(cursor, Response):
        await websocket.close(code=1008, reason="Invalid event cursor")
        return
    kinds = _kinds(websocket)
    if isinstance(kinds, Response):
        await websocket.close(code=1008, reason="Invalid event kinds")
        return
    app_state = AppState(websocket)
    params = parse_connection_params(app_state)
    if isinstance(params, ConnectionRejection):
        await websocket.close(params.code, params.reason)
        return
    bridge = _context(websocket).bridge
    try:
        notebook = await _notebook(websocket)
    except (NotFound, Conflict) as exc:
        await websocket.close(code=1008, reason=str(exc))
        return
    manager = app_state.session_manager
    path = manager.notebook_path(params.file_key)
    record = bridge.index.notebook_for(path)
    existing = manager.get_session(params.session_id)
    if (
        record is None
        or record.id != notebook.id
        or (existing is not None and existing.app_file_manager.path != path)
    ):
        await websocket.close(
            code=1008, reason="Session notebook does not match"
        )
        return
    await SessionEventStream(
        websocket,
        notebook=notebook,
        bridge=bridge,
        manager=manager,
        params=params,
        kinds=kinds,
        cursor=cursor,
    ).start()


async def _notebook_events_ws(websocket: WebSocket) -> None:
    """Send a snapshot or replay, then live notebook events."""
    cursor = _cursor(websocket)
    if isinstance(cursor, Response):
        await websocket.close(code=1008, reason="Invalid event cursor")
        return
    kinds = _kinds(websocket)
    if isinstance(kinds, Response):
        await websocket.close(code=1008, reason="Invalid event kinds")
        return
    run_id = websocket.query_params.get("run_id")
    if run_id == "":
        await websocket.close(code=1008, reason="run_id must not be empty")
        return
    try:
        notebook = await _notebook(websocket)
        attachment = notebook.attach(
            identity=websocket.headers.get(ATTACHMENT_IDENTITY),
            kind=websocket.headers.get(ATTACHMENT_KIND),
            name=websocket.headers.get(ATTACHMENT_NAME),
        )
    except (NotFound, Conflict) as exc:
        await websocket.close(code=1008, reason=str(exc))
        return
    except msgspec.ValidationError as exc:
        await websocket.close(code=1008, reason=_attachment_problem(exc))
        return

    bridge = _context(websocket).bridge

    async def send_events(
        subscription: _EventSubscription, cancel_scope: CancelScope
    ) -> None:
        try:
            for event in subscription.initial:
                await websocket.send_text(serialize_event(event))
            while True:
                event = await subscription.next()
                await websocket.send_text(serialize_event(event))
        except WebSocketDisconnect:
            cancel_scope.cancel()

    message = None
    try:
        with _subscribe_events(
            bridge,
            cursor,
            kinds,
            notebook_id=notebook.id,
            run_id=run_id,
            include_session=True,
        ) as subscription:
            await websocket.accept()
            async with create_task_group() as tasks:
                tasks.start_soon(send_events, subscription, tasks.cancel_scope)
                try:
                    message = await websocket.receive()
                finally:
                    tasks.cancel_scope.cancel()
            if (
                message is not None
                and message["type"] != "websocket.disconnect"
            ):
                await websocket.close(
                    code=1003, reason="This socket only sends events"
                )
    except WebSocketDisconnect:
        pass
    finally:
        notebook.detach(attachment.id)


def _cursor(request: HTTPConnection) -> str | Response | None:
    try:
        return stream_options.cursor(request)
    except ValueError as exc:
        return problem("invalid-request", str(exc))


def _kinds(request: HTTPConnection) -> set[str] | Response | None:
    try:
        return stream_options.kinds(request)
    except ValueError as exc:
        return problem("invalid-request", str(exc))


def _attachment_problem(error: msgspec.ValidationError) -> str:
    """Name the request header behind a rejected attachment field."""
    detail = str(error)
    for field, header in _ATTACHMENT_HEADERS.items():
        if detail.endswith(f"`$.{field}`"):
            return f"{header} is invalid"
    return "attachment headers are invalid"


def _initial_events(
    bridge: SessionBridge,
    cursor: str | None,
    kinds: set[str] | None,
    *,
    notebook_id: protocol.NotebookId | None,
    run_id: str | None = None,
    include_session: bool = False,
) -> list[RoutedEvent]:
    """Capture a snapshot or replay, with `ready` marking its end."""
    events = bridge.host.events(
        cursor, notebook_id=notebook_id, kinds=kinds, run_id=run_id
    )
    needs_snapshot = cursor is None or isinstance(
        events[0].event, protocol.ResetEvent
    )
    if include_session and notebook_id is not None and needs_snapshot:
        ready = events.pop()
        events.extend(
            event
            for event in bridge.session_snapshot(notebook_id)
            if event.wanted(kinds, run_id)
        )
        events.append(ready)
    return events


class _EventSubscription:
    def __init__(
        self, initial: list[RoutedEvent], queue: asyncio.Queue[RoutedEvent]
    ) -> None:
        self.initial = initial
        self._reader = AsyncQueueReader(queue)
        self._ready_id = initial[-1].position or 0

    async def next(self) -> RoutedEvent:
        """Wait for a live event not already covered by the initial state."""
        while True:
            event = await self._reader.get()
            if event.position is None or event.position > self._ready_id:
                return event


@contextmanager
def _subscribe_events(
    bridge: SessionBridge,
    cursor: str | None,
    kinds: set[str] | None,
    *,
    notebook_id: protocol.NotebookId | None,
    run_id: str | None = None,
    include_session: bool = False,
) -> Iterator[_EventSubscription]:
    queue: asyncio.Queue[RoutedEvent] = asyncio.Queue()
    # Subscribe and capture state in one event-loop turn to avoid lost updates.
    unsubscribe = bridge.host.subscribe(
        queue.put_nowait,
        notebook_id=notebook_id,
        kinds=kinds,
        run_id=run_id,
    )
    try:
        initial = _initial_events(
            bridge,
            cursor,
            kinds,
            notebook_id=notebook_id,
            run_id=run_id,
            include_session=include_session,
        )
        yield _EventSubscription(initial, queue)
    finally:
        unsubscribe()


class _EventStreamResponse(StreamingResponse):
    def __init__(
        self, subscription: _EventSubscription, cleanup: ExitStack
    ) -> None:
        async def body() -> AsyncIterator[bytes]:
            for event in subscription.initial:
                yield _frame(event)
            while True:
                try:
                    event = await asyncio.wait_for(
                        subscription.next(), PING_SECONDS
                    )
                except TimeoutError:
                    yield PING
                    continue
                yield _frame(event)

        super().__init__(
            body(), media_type="text/event-stream", headers=SSE_HEADERS
        )
        self._cleanup = cleanup

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        with self._cleanup:
            await super().__call__(scope, receive, send)


def _stream(
    context: HostContext,
    cursor: str | None,
    kinds: set[str] | None,
    *,
    notebook_id: protocol.NotebookId | None,
    run_id: str | None = None,
    on_close: Callable[[], None] | None = None,
) -> Response:
    # Capture the initial events in the same turn that created the attachment.
    with ExitStack() as stack:
        if on_close is not None:
            stack.callback(on_close)
        subscription = stack.enter_context(
            _subscribe_events(
                context.bridge,
                cursor,
                kinds,
                notebook_id=notebook_id,
                run_id=run_id,
            )
        )
        return _EventStreamResponse(subscription, stack.pop_all())


def _frame(event: RoutedEvent) -> bytes:
    """Encode an event as an SSE frame."""
    return serialize_sse_event(event).encode()


# ---- runtimes ------------------------------------------------------------------


# ---- runs ----------------------------------------------------------------------
