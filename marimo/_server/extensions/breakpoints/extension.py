# Copyright 2026 Marimo. All rights reserved.
"""The notebook's debugger breakpoints."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from marimo._core import protocol
from marimo._core.errors import Invalid
from marimo._core.result import Ok
from marimo._runtime.commands import SetBreakpointsCommand
from marimo._server.extensions.breakpoints import _generated as api
from marimo._types.ids import CellId_t

if TYPE_CHECKING:
    from collections.abc import Iterator

    from marimo._server.extensions.scope import NotebookScope


class Breakpoints(api.Handlers):
    """Keep breakpoints for the lifetime of the loaded notebook."""

    def __init__(self, scope: NotebookScope[api.Breakpoints]) -> None:
        self._scope = scope
        scope.put(api.Breakpoints(cells={}))

    def _send(self, record: api.Breakpoints) -> None:
        self._scope.runtime.send(
            SetBreakpointsCommand(
                breakpoints={
                    CellId_t(cell): list(lines)
                    for cell, lines in record.cells.items()
                }
            )
        )

    @contextmanager
    def bind_runtime(self, _runtime_id: protocol.RuntimeId) -> Iterator[None]:
        """Install the notebook's breakpoints before the kernel is ready."""
        record = self._scope.record
        assert record is not None
        self._send(record)
        yield

    async def replace(self, call: api.Replace.Call) -> api.Replace.Result:
        """Replace the notebook's set and update its kernel if ready."""
        if "" in call.body.cells:
            raise Invalid("A breakpoint cell id must be nonempty")
        cells = {
            cell: tuple(sorted(set(lines)))
            for cell, lines in call.body.cells.items()
            if lines
        }
        record = api.Breakpoints(cells=cells)
        if record == self._scope.record:
            return Ok(record)
        runtime = self._scope.notebook.live_runtime
        if runtime is not None and isinstance(
            runtime.state, protocol.RuntimeReady
        ):
            self._send(record)
        return Ok(
            self._scope.put(record, request_id=call.headers.idempotency_key)
        )


@contextmanager
def open(  # ruff: ignore[builtin-variable-shadowing]
    scope: NotebookScope[api.Breakpoints],
) -> Iterator[Breakpoints]:
    """Serve calls with one handler across this notebook's runtime changes."""
    state = Breakpoints(scope)
    with scope.runtime.while_ready(state.bind_runtime):
        yield state
