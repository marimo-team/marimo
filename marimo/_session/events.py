# Copyright 2026 Marimo. All rights reserved.
"""Event system for session lifecycle events.

Provides an event bus and listeners for session creation, closure, and resumption.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from marimo import _loggers
from marimo._messaging.types import KernelMessage
from marimo._types.ids import ConsumerId, SessionId

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from marimo._messaging.notification import NotificationMessage
    from marimo._runtime import commands
    from marimo._session.session import Session

LOGGER = _loggers.marimo_logger()


class SessionEventListener:
    """Base class for session event listeners.

    Not all methods need to be implemented.
    """

    async def on_session_created(self, session: Session) -> None:
        """Called when a session is created."""
        del session

    async def on_session_closed(self, session: Session) -> None:
        """Called when a session is closed."""
        del session

    async def on_session_resumed(
        self, session: Session, old_id: SessionId
    ) -> None:
        """Called when a session is resumed with a new ID."""
        del session
        del old_id

    async def on_session_notebook_renamed(
        self, session: Session, old_path: str | None
    ) -> None:
        """Called when a session notebook is renamed."""
        del session
        del old_path

    def on_notification_sent(
        self, session: Session, notification: KernelMessage
    ) -> None:
        """Called before a session notification is broadcast to consumers."""
        del session
        del notification

    def on_notification_decoded(
        self,
        session: Session,
        raw: KernelMessage,
        notification: NotificationMessage,
    ) -> None:
        """Observe a shared notification without mutating it, before delivery."""
        del notification
        self.on_notification_sent(session, raw)

    def on_received_command(
        self,
        session: Session,
        request: commands.CommandMessage,
        from_consumer_id: ConsumerId | None,
    ) -> None:
        """Called when a command is received."""
        del session
        del request
        del from_consumer_id


class SessionEventBus:
    """Event bus for coordinating session lifecycle events.

    Allows components to react to session events without tight coupling.
    """

    def __init__(self) -> None:
        self._listeners: list[SessionEventListener] = []

    def subscribe(self, listener: SessionEventListener) -> None:
        """Subscribe a listener to session events."""
        self._listeners.append(listener)

    def unsubscribe(self, listener: SessionEventListener) -> None:
        """Unsubscribe a listener from session events."""
        if listener in self._listeners:
            self._listeners.remove(listener)

    def _emit(
        self,
        event_name: str,
        call: Callable[[SessionEventListener], None],
        *,
        required: SessionEventListener | None = None,
    ) -> None:
        """Dispatch a synchronous event to all listeners."""
        listeners = list(self._listeners)
        if required is not None:
            if not any(item is required for item in listeners):
                raise RuntimeError(
                    "The required session listener is not subscribed"
                )
            # Observers should only see commands the queue accepted.
            call(required)
        for listener in listeners:
            if listener is required:
                continue
            try:
                call(listener)
            except Exception as e:
                LOGGER.error(
                    "Error handling %s for listener %s: %s",
                    event_name,
                    listener,
                    e,
                )

    async def _emit_async(
        self,
        event_name: str,
        call: Callable[[SessionEventListener], Awaitable[None]],
    ) -> None:
        """Dispatch an async event to all listeners."""
        for listener in list(self._listeners):
            try:
                await call(listener)
            except Exception as e:
                LOGGER.error(
                    "Error handling %s for listener %s: %s",
                    event_name,
                    listener,
                    e,
                )

    async def emit_session_created(self, session: Session) -> None:
        """Emit a session created event."""
        await self._emit_async(
            "session_created",
            lambda listener: listener.on_session_created(session),
        )

    async def emit_session_closed(self, session: Session) -> None:
        """Emit a session closed event."""
        await self._emit_async(
            "session_closed",
            lambda listener: listener.on_session_closed(session),
        )

    async def emit_session_resumed(
        self, session: Session, old_id: SessionId
    ) -> None:
        """Emit a session resumed event."""
        await self._emit_async(
            "session_resumed",
            lambda listener: listener.on_session_resumed(session, old_id),
        )

    async def emit_session_notebook_renamed(
        self, session: Session, old_path: str | None
    ) -> None:
        """Emit a session renamed event."""
        await self._emit_async(
            "session_notebook_renamed",
            lambda listener: listener.on_session_notebook_renamed(
                session, old_path
            ),
        )

    def emit_notification_sent(
        self,
        session: Session,
        notification: KernelMessage,
        decoded: NotificationMessage | None = None,
    ) -> None:
        """Notify listeners before broadcasting to session consumers."""
        self._emit(
            "notification_sent",
            lambda listener: (
                listener.on_notification_decoded(
                    session, notification, decoded
                )
                if decoded is not None
                else listener.on_notification_sent(session, notification)
            ),
        )

    def emit_received_command(
        self,
        session: Session,
        request: commands.CommandMessage,
        from_consumer_id: ConsumerId | None,
        *,
        required: SessionEventListener | None = None,
    ) -> None:
        """Propagate delivery errors from the required queue to the submitter."""
        self._emit(
            "received_command",
            lambda listener: listener.on_received_command(
                session, request, from_consumer_id
            ),
            required=required,
        )
