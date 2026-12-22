# Copyright 2026 Marimo. All rights reserved.
"""Extensions owned by one loaded editor notebook."""

from __future__ import annotations

from contextlib import ExitStack
from typing import TYPE_CHECKING, TypeVar

from marimo import _loggers
from marimo._core.errors import NotFound
from marimo._server.extensions.breakpoints import (
    _generated as breakpoint_api,
    extension as breakpoints,
)
from marimo._server.extensions.configuration import (
    _generated as configuration_api,
    extension as configuration,
)
from marimo._server.extensions.scope import NotebookScope, RuntimeAccess

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from contextlib import AbstractContextManager

    from marimo._config.manager import MarimoConfigManager
    from marimo._core import protocol
    from marimo._core.notebook import Notebook
    from marimo._core.stream import RoutedEvent
    from marimo._server.extensions.api import Call
    from marimo._server.extensions.scope import EventFactory
    from marimo._session.session import Session

LOGGER = _loggers.marimo_logger()

_Handlers = TypeVar("_Handlers")
_Record = TypeVar("_Record")


class NotebookExtensions:
    """Manage the extensions installed on one loaded editor notebook.

    Each extension opens once. Its runtime bindings enter and exit as
    kernel sessions attach and detach.
    """

    def __init__(
        self,
        notebook: Notebook,
        config_manager: MarimoConfigManager | None = None,
        *,
        writable: bool = True,
    ) -> None:
        self.config_manager = config_manager
        self._notebook = notebook
        self._lifetime = ExitStack()
        self._bound = ExitStack()
        self._snapshots: list[Callable[[], RoutedEvent | None]] = []
        self._runtime = RuntimeAccess()
        self._breakpoints = self.install(
            breakpoints.open, breakpoint_api.event
        )

        self._configuration: configuration.Configuration | None = (
            self.install(
                lambda scope: configuration.open(
                    scope, config_manager, writable=writable
                ),
                configuration_api.event,
            )
            if config_manager is not None
            else None
        )

    async def handle(self, call: Call) -> protocol.api.Result:
        """Dispatch a decoded call to the handler installed on this notebook."""
        if isinstance(call, configuration_api.Set.Call):
            if self._configuration is None:
                raise NotFound("Configuration is unavailable")
            return await configuration_api.handle(self._configuration, call)
        return await breakpoint_api.handle(self._breakpoints, call)

    def install(
        self,
        factory: Callable[
            [NotebookScope[_Record]], AbstractContextManager[_Handlers]
        ],
        event: EventFactory[_Record],
    ) -> _Handlers:
        """Open an extension and return the handlers yielded by its factory.

        Install before the first session attaches. The factory stays open
        until `close`. Its scope uses `event` to wrap records for the stream.
        """
        scope = NotebookScope(self._notebook, self._runtime, event)
        handlers = self._lifetime.enter_context(factory(scope))
        self._snapshots.append(scope._snapshot)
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
