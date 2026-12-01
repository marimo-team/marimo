# Copyright 2026 Marimo. All rights reserved.
"""Editor and app sessions carried by the host event stream."""

from __future__ import annotations

import asyncio
from contextlib import aclosing
from dataclasses import dataclass
from typing import TYPE_CHECKING

from starlette.websockets import WebSocket, WebSocketDisconnect, WebSocketState

from marimo._core import protocol
from marimo._core.stream import RoutedEvent
from marimo._messaging.notification import (
    ConsumerCapabilitiesNotification,
    KernelStartupErrorNotification,
)
from marimo._messaging.serde import deserialize_kernel_message
from marimo._server.api.endpoints.ws.notification_filter import (
    should_filter_operation,
)
from marimo._server.api.endpoints.ws.session_handler import SessionHandler
from marimo._server.codes import WebSocketCloseReason, WebSocketCodes
from marimo._server.host.events import (
    EditorNotifications,
    MarimoEvent,
    SessionFrameEncoder,
    serialize_event,
    serialize_sse_event,
)
from marimo._server.sse import (
    HEARTBEAT_EVENT,
    format_close_event,
    wait_for_http_disconnect,
)
from marimo._session.managers.ipc import KernelStartupError
from marimo._utils.asyncio_utils import AsyncQueueReader, cancel_and_wait

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    from starlette.requests import Request

    from marimo._core.notebook import Notebook
    from marimo._messaging.notification import NotificationMessage
    from marimo._messaging.types import KernelMessage
    from marimo._server.api.endpoints.ws.ws_connection_validator import (
        ConnectionParams,
    )
    from marimo._server.host.bridge import SessionBridge
    from marimo._server.session_manager import SessionManager
    from marimo._session.session import Session


@dataclass(frozen=True)
class _Close:
    code: int
    reason: str


class SessionEventStream(SessionHandler):
    """Merge host events with the session's private notification delivery."""

    snapshot_scope = "editor"

    def __init__(
        self,
        connection: WebSocket | Request,
        *,
        notebook: Notebook | None,
        bridge: SessionBridge,
        manager: SessionManager,
        params: ConnectionParams,
        kinds: set[str] | None,
        cursor: str | None,
        heartbeat_seconds: float = 20.0,
    ) -> None:
        super().__init__(
            manager=manager,
            params=params,
            mode=manager.mode,
        )
        self.connection = connection
        self.heartbeat_seconds = heartbeat_seconds
        self._stream_finished = False
        self.notebook = notebook
        self.bridge = bridge
        self._notifications = EditorNotifications()
        self.kinds = kinds
        self.cursor = cursor
        self._attachment: protocol.Attachment | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._ready_id = 0
        self._ready_sent = asyncio.Event()
        self._events: asyncio.Queue[RoutedEvent | _Close | None] = (
            asyncio.Queue()
        )

    def notify(self, notification: KernelMessage) -> None:
        self.notify_decoded(
            notification, deserialize_kernel_message(notification)
        )

    def notify_decoded(
        self, raw: KernelMessage, message: NotificationMessage
    ) -> None:
        del raw
        if self._session is not None and should_filter_operation(
            message.name, is_kiosk=self._is_viewer(self._session)
        ):
            return
        self._queue_notification(message)
        if (
            isinstance(message, ConsumerCapabilitiesNotification)
            and message.consumer_capabilities.edit
            and self._session is not None
        ):
            view = self._session.session_view
            for retained in view.debugger_notifications():
                self._queue_notification(retained)

    def _queue_notification(self, message: NotificationMessage) -> None:
        for event in self._notifications.events(
            self.notebook.id if self.notebook is not None else None,
            message,
            self._session.session_view if self._session is not None else None,
        ):
            if event.wanted(self.kinds):
                self._events.put_nowait(event)

    def _on_host_event(self, event: RoutedEvent) -> None:
        # The session delivers marimo notifications with recipient filtering,
        # including edits that must not echo to the client that sent them.
        if not isinstance(event.event, MarimoEvent) and (
            event.position is None or event.position > self._ready_id
        ):
            self._events.put_nowait(event)

    async def _before_session(self) -> None:
        """Send the notebook as its file has it while the kernel starts."""
        if self.notebook is not None:
            return
        notebook = await self.bridge.notebook_at(self.params.file_key)
        if notebook is None:
            return
        if self.cursor is not None:
            # The client's cursor predates the session it is about to get.
            self._events.put_nowait(RoutedEvent(protocol.ResetEvent(data={})))
            self.cursor = None
        self._subscribe(notebook)
        # A starting session loads the file on the event loop, which would
        # hold back the rest of the snapshot.
        await self._ready_sent.wait()

    async def _prepare_session(self, session: Session) -> None:
        if self.notebook is None:
            if (
                self.cursor is not None
                and self.bridge.notebook_for_session(session) is None
            ):
                self._events.put_nowait(
                    RoutedEvent(protocol.ResetEvent(data={}))
                )
                self.cursor = None
            notebook = await self.bridge.adopt(session)
            if notebook is None:
                raise WebSocketDisconnect(
                    WebSocketCodes.UNEXPECTED_ERROR, "Notebook unavailable"
                )
            self._subscribe(notebook)
        else:
            await self.bridge.bind(self.notebook.id, session)

    def _subscribe(self, notebook: Notebook) -> None:
        self.notebook = notebook
        self._attachment = notebook.attach(identity=self.params.session_id)
        self._unsubscribe = self.bridge.host.subscribe(
            self._on_host_event, notebook_id=notebook.id, kinds=self.kinds
        )
        initial = self.bridge.host.events(
            self.cursor, notebook_id=notebook.id, kinds=self.kinds
        )
        self._ready_id = initial[-1].position or 0
        for event in initial:
            # Native replay must retain the session's recipient filtering.
            if not isinstance(event.event, MarimoEvent):
                self._events.put_nowait(event)

    async def stream(
        self, *, batch_size: int = 1
    ) -> AsyncGenerator[list[RoutedEvent] | _Close | None, None]:
        """Broker the session and deliver its host events until disconnect."""
        try:
            if self.notebook is not None:
                self._subscribe(self.notebook)
            async with self._connection_lifetime(self.connection) as startup:

                async def connect_and_listen() -> None:
                    try:
                        await startup
                        self._check_status_update()
                        await self._wait_for_disconnect()
                    except asyncio.CancelledError:
                        return
                    except KernelStartupError as exc:
                        self._serialize_and_notify(
                            KernelStartupErrorNotification(error=str(exc))
                        )
                        self._request_close(
                            WebSocketCodes.UNEXPECTED_ERROR,
                            WebSocketCloseReason.KERNEL_STARTUP_ERROR,
                        )
                    except WebSocketDisconnect as exc:
                        self._request_close(exc.code, exc.reason or "")
                    finally:
                        self._events.put_nowait(None)

                listening = asyncio.create_task(connect_and_listen())
                reader = AsyncQueueReader(self._events)
                batch: list[RoutedEvent] = []
                try:
                    while True:
                        if batch and (
                            len(batch) >= batch_size or self._events.empty()
                        ):
                            yield batch
                            batch = []
                        try:
                            event = await reader.get(
                                timeout=self.heartbeat_seconds
                            )
                        except TimeoutError:
                            yield None
                            continue
                        if event is None or isinstance(event, _Close):
                            if batch:
                                yield batch
                            if event is None:
                                await listening
                            else:
                                yield event
                            return
                        if isinstance(event.event, MarimoEvent):
                            viewer = self.params.kiosk
                            if self._session is not None:
                                viewer = self._is_viewer(self._session)
                            if should_filter_operation(
                                event.event.data.marimo.name, is_kiosk=viewer
                            ):
                                continue
                        if isinstance(
                            event.event,
                            (protocol.ReadyEvent, protocol.ResetEvent),
                        ):
                            if batch:
                                yield batch
                                batch = []
                            yield [event]
                            if isinstance(event.event, protocol.ReadyEvent):
                                self._ready_sent.set()
                        else:
                            batch.append(event)
                finally:
                    await cancel_and_wait(listening)
        finally:
            self._stream_finished = True
            if self._unsubscribe is not None:
                self._unsubscribe()
            if self.notebook is not None and self._attachment is not None:
                self.notebook.detach(self._attachment.id)

    async def start(self) -> None:
        """Deliver the host stream over a WebSocket."""
        websocket = self.connection
        assert isinstance(websocket, WebSocket)
        compact = websocket.query_params.get("frames") == "compact-v1"
        encoder = SessionFrameEncoder()
        await websocket.accept()
        try:
            async with aclosing(
                self.stream(batch_size=64 if compact else 1)
            ) as events:
                async for event in events:
                    if isinstance(event, _Close):
                        if (
                            websocket.client_state
                            is not WebSocketState.DISCONNECTED
                        ):
                            await websocket.close(event.code, event.reason)
                    elif event is not None:
                        include_code = (
                            self.manager.should_send_code_to_frontend()
                        )
                        if compact:
                            for frame in encoder.frames(
                                event, include_code=include_code
                            ):
                                await websocket.send_text(frame)
                        else:
                            await websocket.send_text(
                                serialize_event(
                                    event[0], include_code=include_code
                                )
                            )
        except WebSocketDisconnect:
            pass

    async def sse(self) -> AsyncGenerator[str, None]:
        """Frame the same host envelopes as SSE, including close and heartbeat."""
        async with aclosing(self.stream()) as events:
            async for event in events:
                if isinstance(event, _Close):
                    yield format_close_event(event.code, event.reason)
                elif event is None:
                    yield HEARTBEAT_EVENT
                else:
                    yield serialize_sse_event(
                        event[0],
                        include_code=self.manager.should_send_code_to_frontend(),
                    )

    async def _wait_for_disconnect(self) -> None:
        if isinstance(self.connection, WebSocket):
            while True:
                message = await self.connection.receive()
                if message["type"] == "websocket.disconnect":
                    return
        else:
            await wait_for_http_disconnect(self.connection)

    def _request_close(self, code: int, reason: str) -> None:
        self._events.put_nowait(_Close(code, reason))

    def _is_transport_connected(self) -> bool:
        return not self._stream_finished
