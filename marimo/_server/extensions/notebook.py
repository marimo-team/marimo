# Copyright 2026 Marimo. All rights reserved.
"""Extensions owned by one loaded notebook."""

from __future__ import annotations

from contextlib import ExitStack
from typing import TYPE_CHECKING, TypeVar

from marimo import _loggers
from marimo._core.errors import Forbidden
from marimo._server.extensions.breakpoints import (
    _generated as breakpoint_api,
    extension as breakpoints,
)
from marimo._server.extensions.data_sources import (
    _generated as discovery_api,
    extension as discovery,
)
from marimo._server.extensions.scope import NotebookScope, RuntimeAccess

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Iterator
    from contextlib import AbstractContextManager

    from marimo._core import protocol
    from marimo._core.notebook import Notebook
    from marimo._core.stream import RoutedEvent
    from marimo._server.extensions.api import Call
    from marimo._server.extensions.scope import EventFactory
    from marimo._session.model import SessionMode
    from marimo._session.session import Session

LOGGER = _loggers.marimo_logger()

_Handlers = TypeVar("_Handlers")
_Record = TypeVar("_Record")


class NotebookExtensions:
    """Manage the extensions installed on one loaded notebook.

    Each extension opens once. Its runtime bindings enter and exit as
    kernel sessions attach and detach.
    """

    def __init__(self, notebook: Notebook, mode: SessionMode) -> None:
        self._mode = mode
        self._notebook = notebook
        self._lifetime = ExitStack()
        self._bound = ExitStack()
        self._snapshots: list[Callable[[], RoutedEvent | None]] = []
        self._runtime = RuntimeAccess()
        self._breakpoints = self.install(
            breakpoints.open, breakpoint_api.event, modes=breakpoint_api.MODES
        )
        self.install(
            discovery.open, discovery_api.event, modes=discovery_api.MODES
        )

    async def handle(self, call: Call) -> protocol.api.Result:
        """Dispatch a decoded call to the handler installed on this notebook."""
        if self._breakpoints is None:
            raise Forbidden("Breakpoints are unavailable in this session mode")
        return await breakpoint_api.handle(self._breakpoints, call)

    def install(
        self,
        factory: Callable[
            [NotebookScope[_Record]], AbstractContextManager[_Handlers]
        ],
        event: EventFactory[_Record],
        *,
        modes: Collection[SessionMode],
    ) -> _Handlers | None:
        """Open an extension in its declared session modes and return its handlers.

        Install before the first session attaches. The factory stays open
        until `close`. Its scope uses `event` to wrap records for the stream.
        """
        if self._mode not in modes:
            return None
        scope = NotebookScope(self._notebook, self._runtime, event)
        handlers = self._lifetime.enter_context(factory(scope))
        self._snapshots.append(scope.snapshot)
        return handlers

    def attach(self, runtime_id: protocol.RuntimeId, session: Session) -> None:
        """Bind every extension to the session. On failure, unwind them all."""
        self.detach()
        self._bound.enter_context(self._runtime._bind(runtime_id, session))

    def detach(self) -> None:
        """Exit the runtime bindings. The extension factories stay open."""
        try:
            self._bound.close()
        except Exception:
            LOGGER.exception(
                "Error detaching extensions for %s", self._notebook.id
            )

    def snapshot(self) -> Iterator[RoutedEvent]:
        """Yield each retained extension record for inclusion before `ready`."""
        for read in self._snapshots:
            if (event := read()) is not None:
                yield event

    def close(self) -> None:
        """Detach the runtime, then exit the factories in reverse install order."""
        try:
            self.detach()
        finally:
            self._snapshots.clear()
            try:
                self._lifetime.close()
            except Exception:
                LOGGER.exception(
                    "Error closing extensions for %s", self._notebook.id
                )
