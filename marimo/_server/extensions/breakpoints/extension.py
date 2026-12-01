# Copyright 2026 Marimo. All rights reserved.
"""Breakpoint requests for the notebook's attached runtime."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from marimo._core import protocol
from marimo._core.errors import Conflict, Invalid, NoRuntime
from marimo._core.result import Ok
from marimo._runtime.commands import SetBreakpointsCommand
from marimo._server.extensions.breakpoints import _generated as api
from marimo._types.ids import CellId_t

if TYPE_CHECKING:
    from collections.abc import Iterator

    from marimo._server.extensions.scope import NotebookScope


class Breakpoints(api.Handlers):
    """Keep the breakpoint set shared by editors of one notebook.

    The record identifies the runtime it belongs to. Editors recover it
    on reconnect, and a new runtime starts with an empty set.
    """

    def __init__(self, scope: NotebookScope[api.Breakpoints]) -> None:
        self._scope = scope

    @contextmanager
    def bind_runtime(self, runtime_id: protocol.RuntimeId) -> Iterator[None]:
        """Publish an empty set on attach and drop the record on detach.

        Connected editors discard the old set when they see the runtime end.
        """
        self._scope.put(api.Breakpoints(runtime_id=runtime_id, cells={}))
        try:
            yield
        finally:
            self._scope.clear()

    async def replace(self, call: api.Replace.Call) -> api.Replace.Result:
        """Replace all breakpoints in the current runtime and return its record.

        Lines are one-based. Duplicates count once and an empty `cells`
        mapping clears the set. An unchanged set returns the current
        record without queuing a command or publishing an event.

        Raises `NoRuntime` when the notebook has no live runtime and
        `Conflict` while the runtime is starting or stopping. An empty
        cell ID raises `Invalid`.
        """
        runtime = self._scope.notebook.live_runtime
        if runtime is None:
            raise NoRuntime("The notebook has no live runtime")
        current = self._scope.record
        if current is None or not isinstance(
            runtime.state, protocol.RuntimeReady
        ):
            raise Conflict("The runtime is not ready")
        if "" in call.body.cells:
            raise Invalid("A breakpoint cell id must be nonempty")
        cells = {
            cell: tuple(sorted(set(lines)))
            for cell, lines in call.body.cells.items()
            if lines
        }
        if cells != current.cells:
            self._scope.runtime.send(
                SetBreakpointsCommand(
                    breakpoints={
                        CellId_t(cell): list(lines)
                        for cell, lines in cells.items()
                    }
                )
            )
            current = self._scope.put(
                api.Breakpoints(runtime_id=runtime.id, cells=cells),
                request_id=call.headers.idempotency_key,
            )
        return Ok(current)


@contextmanager
def open(  # noqa: A001
    scope: NotebookScope[api.Breakpoints],
) -> Iterator[Breakpoints]:
    """Serve calls with one handler across this notebook's runtime changes."""
    state = Breakpoints(scope)
    with scope.runtime.while_ready(state.bind_runtime):
        yield state
