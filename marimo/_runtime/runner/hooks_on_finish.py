# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from marimo import _loggers
from marimo._messaging.errors import (
    ANCESTOR_RAISED,
    Error,
    MarimoAncestorPreventedError,
    MarimoAncestorStoppedError,
    MarimoExceptionRaisedError,
    MarimoInterruptionError,
    MarimoStrictExecutionError,
)
from marimo._messaging.notification import ExecutionSkipped
from marimo._messaging.notification_utils import CellNotificationUtils
from marimo._runtime.context.utils import get_mode
from marimo._runtime.control_flow import MarimoStopError
from marimo._runtime.runner.hook_context import (
    ExceptionOrError,
    OnFinishHookContext,
)
from marimo._runtime.runner.hooks import OnFinishHook
from marimo._tracer import kernel_tracer
from marimo._types.ids import CellId_t

LOGGER = _loggers.marimo_logger()


@kernel_tracer.start_as_current_span("send_interrupt_errors")
def _send_interrupt_errors(ctx: OnFinishHookContext) -> None:
    if ctx.cells_to_run:
        assert ctx.interrupted
        for cid in ctx.cells_to_run:
            # `cid` was not run
            ctx.graph.cells[cid].set_runtime_state("idle")
            CellNotificationUtils.broadcast_error(
                data=[MarimoInterruptionError()],
                # these cells are transitioning from queued to stopped
                # (interrupted); they didn't get to run, so their consoles
                # reflect a previous run and should be cleared
                clear_console=True,
                cell_id=cid,
                execution_id=ctx.execution_ids.get(cid),
                code=ctx.graph.cells[cid].code,
            )


def _ancestor_error(
    raising_cell: CellId_t, exception: ExceptionOrError
) -> Error:
    if isinstance(exception, MarimoStopError):
        return MarimoAncestorStoppedError(
            msg=(
                "This cell wasn't run because an "
                "ancestor was stopped with `mo.stop`: "
            ),
            raising_cell=raising_cell,
        )
    if isinstance(exception, MarimoStrictExecutionError):
        return MarimoAncestorPreventedError(
            msg=(
                "This cell wasn't run because an "
                f"ancestor failed to resolve the "
                f"reference `{exception.ref}` : "
            ),
            raising_cell=raising_cell,
            blamed_cell=exception.blamed_cell,
        )
    return MarimoExceptionRaisedError(
        msg=f"An ancestor raised an exception ({type(exception).__name__}): ",
        exception_type=ANCESTOR_RAISED,
        raising_cell=raising_cell,
    )


def skipped_outcome(
    raising_cell: CellId_t, exception: ExceptionOrError
) -> ExecutionSkipped:
    cause = _ancestor_error(raising_cell, exception)
    if isinstance(cause, MarimoAncestorStoppedError):
        return ExecutionSkipped("upstream-stopped", cause)
    if isinstance(cause, MarimoExceptionRaisedError) and get_mode() == "run":
        cause.msg = "An ancestor raised an exception"
    return ExecutionSkipped("upstream-failed", cause)


@kernel_tracer.start_as_current_span("send_cancellation_errors")
def _send_cancellation_errors(ctx: OnFinishHookContext) -> None:
    for raising_cell in ctx.cancelled_cells:
        for cid in ctx.cancelled_cells[raising_cell]:
            # `cid` was not run
            cell = ctx.graph.cells[cid]
            if cell.runtime_state != "idle":
                # the cell raising an exception will already be
                # idle, but its descendants won't be.
                cell.set_runtime_state("idle")

            exception = ctx.exceptions[raising_cell]
            data = _ancestor_error(raising_cell, exception)
            CellNotificationUtils.broadcast_error(
                data=[data],
                # these cells are transitioning from queued to stopped
                # (interrupted); they didn't get to run, so their consoles
                # reflect a previous run and should be cleared
                clear_console=True,
                cell_id=cid,
                execution_id=ctx.execution_ids.get(cid),
                code=cell.code,
            )


@kernel_tracer.start_as_current_span("flush_cache_manifests")
def _flush_cache_manifests(ctx: OnFinishHookContext) -> None:
    """Write out the cache entries this run recorded.

    Once per run rather than once per entry. A manifest names every key the
    notebook produced, and is rewritten whole.
    """
    del ctx
    from marimo._runtime.context import safe_get_context
    from marimo._save.manifest import flush_dirty_manifests

    context = safe_get_context()
    if context is not None:
        flush_dirty_manifests(context)


ON_FINISH_HOOKS: list[OnFinishHook] = [
    _send_interrupt_errors,
    _send_cancellation_errors,
    _flush_cache_manifests,
]
