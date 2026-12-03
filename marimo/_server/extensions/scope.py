# Copyright 2026 Marimo. All rights reserved.
"""The notebook state and kernel operations available to an extension."""

from __future__ import annotations

import asyncio
from contextlib import AbstractContextManager, ExitStack, contextmanager
from typing import TYPE_CHECKING, Generic, Protocol, TypeVar

from msgspec import UNSET, UnsetType

from marimo._core.errors import Conflict
from marimo._core.ids import mint
from marimo._core.stream import RoutedEvent, utcnow
from marimo._session.extensions.types import EventAwareExtension
from marimo._types.ids import RequestId

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from datetime import datetime

    from marimo._core import protocol
    from marimo._core.notebook import Notebook
    from marimo._core.stream import ExtensionEvent
    from marimo._messaging.types import KernelMessage
    from marimo._runtime.commands import CommandMessage
    from marimo._session.session import Session

    RuntimeBinding = Callable[
        [protocol.RuntimeId], AbstractContextManager[None]
    ]

_Record = TypeVar("_Record")
_Record_contra = TypeVar("_Record_contra", contravariant=True)


class EventFactory(Protocol[_Record_contra]):
    """Build the same kind of event for a live update and a snapshot.

    A live update carries its publication time and, when a request caused
    it, the request ID. A snapshot carries only the retained record.
    """

    def __call__(
        self,
        record: _Record_contra,
        *,
        request_id: str | UnsetType = UNSET,
        time: datetime | UnsetType = UNSET,
    ) -> ExtensionEvent: ...


class _CorrelatedReply(Protocol):
    @property
    def request_id(self) -> RequestId: ...


_Reply = TypeVar("_Reply", bound=_CorrelatedReply)


class _PendingReply(EventAwareExtension, Generic[_Reply]):
    def __init__(self, reply_type: type[_Reply]) -> None:
        super().__init__()
        self.request_id = mint(RequestId, "req")
        self.reply_type = reply_type
        self.future: asyncio.Future[_Reply] = (
            asyncio.get_running_loop().create_future()
        )

    def on_notification_decoded(
        self, session: Session, raw: KernelMessage, notification: object
    ) -> None:
        del session, raw
        if (
            isinstance(notification, self.reply_type)
            and notification.request_id == self.request_id
            and not self.future.done()
        ):
            self.future.set_result(notification)

    def on_detach(self) -> None:
        self.future.cancel()
        super().on_detach()


class RuntimeAccess:
    """Access the notebook's current kernel session across runtime restarts."""

    def __init__(self) -> None:
        self._bindings: list[RuntimeBinding] = []
        self._session: Session | None = None

    def send(self, command: CommandMessage) -> None:
        """Queue a kernel command. Raise `Conflict` if no session is attached."""
        if self._session is None:
            raise Conflict("The runtime is not ready")
        self._session.put_control_request(command, from_consumer_id=None)

    async def request(
        self,
        command: Callable[[RequestId], CommandMessage],
        reply: type[_Reply],
    ) -> _Reply:
        """Send a kernel command and await its reply on the attached session.

        `command` receives a fresh request ID. The kernel must echo that ID
        on a notification of type `reply`, so concurrent calls can finish
        in any order. Returning or cancelling the call removes its listener.
        """
        if self._session is None:
            raise Conflict("The runtime is not ready")
        pending = _PendingReply(reply)
        with self._session.scoped(pending):
            self.send(command(pending.request_id))
            return await pending.future

    @contextmanager
    def while_ready(self, bind: RuntimeBinding) -> Iterator[None]:
        """Enter a context manager for each attached kernel session.

        Register during `open`, before the first session attaches. The host
        enters `bind(runtime_id)` before it announces the runtime as ready
        and exits it on detach while `send` still targets that session.

        ```python
        with scope.runtime.while_ready(handlers.bind_runtime):
            yield handlers
        ```
        """
        self._bindings.append(bind)
        try:
            yield
        finally:
            self._bindings.remove(bind)

    @contextmanager
    def _bind(
        self, runtime_id: protocol.RuntimeId, session: Session
    ) -> Iterator[None]:
        self._session = session
        try:
            with ExitStack() as bindings:
                for bind in self._bindings:
                    bindings.enter_context(bind(runtime_id))
                yield
        finally:
            self._session = None


class NotebookScope(Generic[_Record]):
    """One extension's view of a loaded notebook.

    The host passes this scope to `open` once per loaded notebook. Editors
    connected to that notebook share the extension's retained record.
    The scope survives kernel restarts and lives until the notebook closes.
    Use `notebook` to inspect notebook state and `runtime` to work with
    the attached kernel.
    """

    def __init__(
        self,
        notebook: Notebook,
        runtime: RuntimeAccess,
        event: EventFactory[_Record],
    ) -> None:
        self.notebook = notebook
        self.runtime = runtime
        self._event = event
        self._record: _Record | None = None

    @property
    def record(self) -> _Record | None:
        """The record a newly connected client would see in its snapshot.

        Starts at `None`. Once published, the record survives runtime
        restarts. Treat it as immutable and use `put` to publish a change.
        """
        return self._record

    def put(
        self, record: _Record, *, request_id: str | None = None
    ) -> _Record:
        """Retain a replacement record for snapshots and return it to the caller.

        Publish an event only when the value changes. For a change caused
        by a request, pass its idempotency key as `request_id` so clients
        can correlate the update.
        """
        if record != self._record:
            self._record = record
            self.notebook.sink.append(
                RoutedEvent(
                    self._event(
                        record,
                        request_id=UNSET if request_id is None else request_id,
                        time=utcnow(),
                    ),
                    notebook_id=self.notebook.id,
                )
            )
        return record

    def snapshot(self) -> RoutedEvent | None:
        """Build this extension's contribution to a notebook snapshot.

        The host includes this event when a new subscriber connects or
        the stream resets.
        """
        if self._record is None:
            return None
        return RoutedEvent(
            self._event(self._record), notebook_id=self.notebook.id
        )
