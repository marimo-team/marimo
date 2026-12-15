# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import ast
import asyncio
import io
import traceback
from contextlib import nullcontext
from itertools import count
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any

from marimo._ast.variables import (
    if_local_then_mangle,
    is_local,
    unmangle_local,
)
from marimo._config.config_schema import ExperimentalConfig, MarimoConfig
from marimo._config.types import ExecutionType, OnCellChangeType
from marimo._dependencies.dependencies import DependencyManager
from marimo._dependencies.errors import ManyModulesNotFoundError
from marimo._loggers import marimo_logger
from marimo._messaging.errors import (
    MarimoExceptionRaisedError,
    MarimoSQLError,
    UnknownError,
)
from marimo._messaging.notification import InterruptedNotification
from marimo._messaging.notification_utils import broadcast_notification
from marimo._messaging.tracebacks import (
    _highlight_traceback,
    format_exception,
    write_traceback,
)
from marimo._runtime import dataflow
from marimo._runtime.context.types import safe_get_context
from marimo._runtime.context.utils import get_mode
from marimo._runtime.control_flow import MarimoInterrupt, MarimoStopError
from marimo._runtime.exceptions import (
    MarimoMissingRefError,
    MarimoRescheduleError,
    MarimoRuntimeException,
    unwrap_user_exception,
)
from marimo._runtime.execution import ExecutionAttempt
from marimo._runtime.executor import (
    DebuggerLifecycle,
    Evaluator,
    ExecutionLifecycle,
    Executor,
    StrictLifecycle,
    resolve_executor,
)
from marimo._runtime.executor.executor import _strip_frame
from marimo._runtime.marimo_pdb import MarimoPdb
from marimo._runtime.runner.hook_context import (
    CancelledCells,
    ExceptionOrError,
    ExecutionContextManager,
)
from marimo._runtime.runner.result import RunResult
from marimo._runtime.runner.scheduler import (
    Scheduler,
    SequentialScheduler,
    active_scheduler,
    take_scheduled_cell,
)
from marimo._sql.error_utils import (
    create_sql_error_from_exception,
    is_sql_parse_error,
)
from marimo._types.globals import MutableGlobals
from marimo._types.ids import CellId_t

LOGGER = marimo_logger()

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from marimo._ast.cell import CellImpl
    from marimo._core.protocol import Revision
    from marimo._runtime.runner.hook_context import (
        PostExecutionHookContext,
    )
    from marimo._runtime.runner.hooks import NotebookCellHooks
    from marimo._runtime.state import State


def _find_aliased_import(code: str, name: str) -> str | None:
    """If `code` imports `name`, return that import re-aliased publicly.

    Builds the suggestion statement for the cell-local NameError hint,
    e.g. `from ibis import _` -> "from ibis import _ as lib". Returns
    None when `code` doesn't parse or doesn't import `name`.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return None
    alias_name = name.lstrip("_") or "lib"
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if (alias.asname or alias.name) == name:
                    module = "." * node.level + (node.module or "")
                    return f"from {module} import {alias.name} as {alias_name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if (alias.asname or alias.name.split(".")[0]) == name:
                    return f"import {alias.name} as {alias_name}"
    return None


def _should_broadcast_data() -> bool:
    """Whether data (variables, datasets, etc.) should be broadcast.

    Returns True only in edit mode for non-embedded contexts.
    """
    from marimo._runtime.context.kernel_context import KernelRuntimeContext
    from marimo._runtime.context.types import get_context
    from marimo._session.model import SessionMode

    ctx = get_context()
    is_edit_mode = (
        isinstance(ctx, KernelRuntimeContext)
        and ctx.session_mode == SessionMode.EDIT
    )
    # We don't broadcast data in embedded contexts, since the variables
    # panel, etc. should only show the top-level graph's variables.
    return is_edit_mode and not ctx.is_embedded()


def cell_filename(cell_id: CellId_t) -> str:
    """Filename to use when running cells through exec."""
    return f"<cell-{cell_id}>"


__all__ = ["RunResult", "Runner", "cell_filename", "should_show_traceback"]


def should_show_traceback(
    exception: ExceptionOrError | None,
) -> bool:
    if exception is None:
        return True

    # Stop "errors" aren't actually errors but rather a control
    # flow mechanism used by mo.stop() to stop execution; as such
    # a traceback should not be shown for them.
    if isinstance(exception, MarimoStopError):
        return False

    # SQL parsing errors happen in SQL cells so showing a
    # python traceback is not useful.
    return not isinstance(exception, MarimoSQLError)


class Runner:
    """Runner for a collection of cells."""

    def __init__(
        self,
        roots: set[CellId_t],
        graph: dataflow.DirectedGraph,
        glbls: MutableGlobals,
        debugger: MarimoPdb | None,
        hooks: NotebookCellHooks,
        execution_mode: OnCellChangeType = "autorun",
        execution_type: ExecutionType = "relaxed",
        excluded_cells: set[CellId_t] | None = None,
        execution_context: ExecutionContextManager | None = None,
        user_config: MarimoConfig | None = None,
        executions: dict[CellId_t, ExecutionAttempt] | None = None,
        plan_execution: Callable[
            [CellId_t, ExecutionAttempt | None], ExecutionAttempt
        ]
        | None = None,
        get_inputs: Callable[[CellImpl], dict[str, Revision | None] | None]
        | None = None,
        executor: Executor | None = None,
        scheduler: Scheduler | None = None,
    ):
        self.graph = graph
        self.debugger = debugger
        self.excluded_cells = excluded_cells or set()
        self.execution_context = execution_context
        self._hooks = hooks
        self.user_config = user_config
        self._executions = executions if executions is not None else {}
        self._get_inputs = get_inputs
        self._plan_execution = plan_execution or (
            lambda cell_id, planned: (
                planned
                if planned is not None
                else ExecutionAttempt.plan(
                    cell_id, self.graph.cells[cell_id].code
                )
            )
        )

        # runtime globals
        self.glbls = glbls
        self.execution_mode: OnCellChangeType = execution_mode
        self.execution_type = execution_type

        # cells that the runner will run, subtracting out cells with errors:
        #
        # cells with errors can't be run, but are still in the graph
        # so that they can be transitioned out of error if a future
        # run request repairs the graph
        self.roots = roots
        self._selected = Runner.compute_cells_to_run(
            self.graph,
            self.roots,
            self.excluded_cells,
            self.execution_mode,
        )

        self._scheduler = (
            scheduler if scheduler is not None else SequentialScheduler()
        )
        self._remaining: Sequence[CellId_t] | None = self._selected
        self._cancelled = CancelledCells()
        self._interrupted = False

        # mapping from cell_id to exception it raised
        self.exceptions: dict[CellId_t, ExceptionOrError] = {}

        self._selected_ids = set(self._selected)
        self._clock = count()
        self._started: dict[CellId_t, int] = {}
        self._finished: dict[CellId_t, int] = {}

        lifecycles: list[ExecutionLifecycle] = []
        if execution_type == "strict":
            lifecycles.append(StrictLifecycle(self.graph))
        if user_config is not None and user_config.runtime.cache_cells:
            from marimo._runtime.executor.lifecycles.cached import (
                CachedLifecycle,
            )

            lifecycles.append(
                CachedLifecycle(
                    self.graph,
                    pin_modules=user_config.runtime.pin_modules,
                )
            )
        # Live debugger and line-timing highlight share one frame-watching
        # lifecycle (a single `sys.settrace` hook). Gated here so there is
        # zero tracing overhead when disabled.
        experimental = (
            self.user_config.experimental
            if self.user_config is not None
            else ExperimentalConfig()
        )
        debugger_on = self.debugger is not None and experimental.debugger
        line_timing_on = experimental.line_timing
        if debugger_on or line_timing_on:
            lifecycles.append(
                DebuggerLifecycle(self.debugger if debugger_on else None)
            )
        # Resolving scans the entry points of every installed distribution.
        self._evaluator = Evaluator(
            executor=executor if executor is not None else resolve_executor(),
            lifecycles=lifecycles,
        )

    @staticmethod
    def compute_cells_to_run(
        graph: dataflow.DirectedGraph,
        roots: set[CellId_t],
        excluded_cells: set[CellId_t],
        execution_mode: OnCellChangeType,
    ) -> list[CellId_t]:
        # Runner always runs stale ancestors, if any.
        cells_to_run = roots.union(
            dataflow.transitive_closure(
                graph,
                roots,
                children=False,
                inclusive=False,
                predicate=lambda cell: cell.stale,
            )
        )

        if execution_mode == "autorun":
            # in autorun/eager mode, descendants are also run;
            cells_to_run = dataflow.transitive_closure(
                graph,
                cells_to_run,
                relatives=dataflow.get_import_block_relatives(graph),
            )

        sorted_cells = dataflow.topological_sort(
            graph,
            cells_to_run - excluded_cells,
        )

        # Overridden cells may be on the path of a UI element update.
        if (
            (ctx := safe_get_context()) is not None
            and ctx.is_embedded()
            and ((overrides := ctx.app.overrides()) is not None)
        ):
            sorted_cells = dataflow.prune_cells_for_overrides(
                graph, sorted_cells, overrides
            )

        return sorted_cells

    @property
    def cells_to_run(self) -> Sequence[CellId_t]:
        if self._remaining is not None:
            return self._remaining
        return self._scheduler.cells_to_run

    @property
    def cancelled_cells(self) -> CancelledCells:
        return self._cancelled

    @property
    def interrupted(self) -> bool:
        return self._interrupted or self._scheduler.interrupted

    @interrupted.setter
    def interrupted(self, value: bool) -> None:
        self._scheduler.interrupted = value

    def cancelled(self, cell_id: CellId_t) -> bool:
        if self._remaining is None:
            return self._scheduler.cancelled(cell_id)
        return cell_id in self._cancelled

    def resolve_state_updates(
        self,
        state_updates: dict[State[Any], CellId_t],
    ) -> set[CellId_t]:
        """
        Get cells that need to be run as a consequence of state updates

        A cell is marked as needing to run if all of the following are true:

            1. The runner was not interrupted.
            2. It was not already run after its setter was called.
            3. It isn't the cell that called the setter (unless the state
               object was configured to allow self loops).
            4. It is not errored (unable to run) or cancelled.
            5. It has among its refs the state object whose setter
               was invoked.

        (3) means that a state update in a given cell will never re-trigger
        the same cell to run. This is similar to how interacting with
        a UI element in the cell that created it won't re-trigger the cell,
        and this behavior is useful when tying UI elements together with a
        state object.

        **Arguments.**

        - state_updates: mapping from state object to the cell that last ran
          its setter
        - errored_cells: cell ids that are unable to run
        """
        # No updates when the runner is interrupted (condition 1)
        if self.interrupted:
            return set()

        cids_to_run: set[CellId_t] = set()
        for state, setter_cell_id in state_updates.items():
            for cid, cell in self.graph.cells.items():
                # Don't re-run cells that already ran with new state (2)
                if (
                    cid in self._started
                    and setter_cell_id in self._finished
                    and self._started[cid] > self._finished[setter_cell_id]
                ):
                    continue
                # No self-loops (3)
                if cid == setter_cell_id and not state.allow_self_loops:
                    continue
                # No errorred/cancelled cells (4)
                if cid in self.excluded_cells or self.cancelled(cid):
                    continue
                # State object in refs (5)
                for ref in cell.refs:
                    # run this cell if any of its refs match the state object
                    # by object ID (via is operator)
                    if ref in self.glbls and self.glbls[ref] is state:
                        cids_to_run.add(cid)
                        break  # cell already matched; skip remaining refs
        return cids_to_run

    def _run_result_from_exception(
        self,
        output: Any,
        unwrapped_exception: BaseException | None,
        cell_id: CellId_t,
    ) -> tuple[RunResult, BaseException | None]:
        exception: ExceptionOrError | None = unwrapped_exception
        if isinstance(exception, MarimoMissingRefError):
            ref, blamed_cell = self._get_blamed_cell(exception)
            # All MarimoMissingRefErrors should be caused caused by
            # NameErrors if they are the cause of MarimoRuntimeExceptions.
            if exception.name_error is not None:
                unwrapped_exception = exception.name_error
            # Provide output context for said missing reference errors.
            if self.execution_type == "strict":
                output = MarimoExceptionRaisedError(
                    f"marimo came across the undefined variable `{ref}` "
                    "during runtime. This is possible in strict mode when "
                    "static analysis is unable to properly resolve the "
                    "reference due  to direct access (e.g. "
                    "`globals()['var']`) or circuitous definitions (e.g.  "
                    "by reassigning variables to different functions). If "
                    "this failure is not the result of either of these "
                    "cases, please consider reporting this issue to "
                    "https://github.com/marimo-team/marimo/issues. "
                    "Definition expected in cell : ",
                    "NameError",
                    blamed_cell,
                )
                exception = output
            elif blamed_cell != cell_id:
                possibly_deleted = any(
                    ref in cell.deleted_refs
                    for cell in self.graph.cells.values()
                )

                deleted_message = (
                    " Another cell may have deleted it with the del operator."
                    if possibly_deleted
                    else ""
                )
                output = MarimoExceptionRaisedError(
                    f"Name `{ref}` is not defined.{deleted_message} "
                    "It was expected to be defined in ",
                    "NameError",
                    blamed_cell,
                )
                exception = output
            else:
                # Default to regular error for self reference in relaxed
                # mode.
                exception = unwrapped_exception
        elif (
            isinstance(unwrapped_exception, NameError)
            and (local_name := getattr(unwrapped_exception, "name", None))
            is not None
            and is_local(local_name)
        ):
            # A cell-local (underscore-prefixed) name that never resolved.
            # Such names are not graph definitions, so the MissingRef path
            # above cannot blame a cell; find one that defines it as a
            # temporary — either raw (no-alias underscore imports, which
            # are deliberately left unmangled) or mangled (every other
            # private). The failing reference may itself be mangled
            # (`_cell_<id>_x`); unmangle so the message and the search use
            # the name the user wrote. Prefer an import definition for the
            # blame: `_` in particular is commonly both an imported API
            # (`from ibis import _`) and a throwaway assignment in
            # unrelated cells.
            local_name, _ = unmangle_local(local_name)
            defining_cell: CellId_t | None = None
            aliased_import: str | None = None
            for cid, other in self.graph.cells.items():
                if cid == cell_id:
                    continue
                if (
                    local_name in other.temporaries
                    or if_local_then_mangle(local_name, cid)
                    in other.temporaries
                ):
                    stmt = _find_aliased_import(other.code, local_name)
                    if defining_cell is None or stmt is not None:
                        defining_cell = cid
                        aliased_import = stmt
                    if stmt is not None:
                        break
            if defining_cell is not None:
                if aliased_import is not None:
                    remedy = (
                        "To use it across cells, alias the import to a "
                        "name without a leading underscore: "
                        f"`{aliased_import}`."
                    )
                else:
                    remedy = (
                        "To use it across cells, remove the leading "
                        "underscore."
                    )
                output = MarimoExceptionRaisedError(
                    f"Name `{local_name}` is not defined. Names prefixed "
                    "with an underscore are local to the cell that "
                    f"defines them. {remedy} `{local_name}` is defined "
                    "as a cell-local name in ",
                    "NameError",
                    defining_cell,
                )
                exception = output
        # Handle other special runtime errors.
        elif isinstance(
            unwrapped_exception,
            (ModuleNotFoundError, ManyModulesNotFoundError),
        ):
            self.missing_packages = True

            # If the user has a library and a file with the same name
            # we should inform that this is a conflict.
            if isinstance(unwrapped_exception, ModuleNotFoundError):
                try:
                    module_name = getattr(unwrapped_exception, "name", "")
                    # Grab the base module name if it's a submodule
                    module_name = module_name.split(".")[0]

                    if Path(
                        f"{module_name}.py"
                    ).exists() and DependencyManager.has(module_name):
                        error_message = f"There is a file named '{module_name}.py' which conflicts with the imported package. Please rename the file."
                        output = MarimoExceptionRaisedError(
                            error_message,
                            unwrapped_exception.__class__.__name__,
                            None,
                        )
                        LOGGER.error(error_message)
                        exception = output
                except Exception:
                    pass
        # Handle SQL parsing errors
        elif unwrapped_exception is not None and is_sql_parse_error(
            unwrapped_exception
        ):
            cell = self.graph.cells[cell_id]
            output = create_sql_error_from_exception(unwrapped_exception, cell)
            exception = output
        elif isinstance(unwrapped_exception, MarimoStopError):
            output = unwrapped_exception.output
            exception = unwrapped_exception
        if (
            isinstance(exception, MarimoExceptionRaisedError)
            and unwrapped_exception is not None
            and get_mode() == "edit"
        ):
            exception.traceback = _highlight_traceback(
                format_exception(unwrapped_exception)
            )
        return RunResult(
            output=output, exception=exception
        ), unwrapped_exception

    async def evaluate_interruptible(self, cell: CellImpl) -> RunResult:
        if self._scheduler.interrupted:
            return RunResult(output=None, exception=asyncio.CancelledError())
        if not cell.is_coroutine() and not self._scheduler.owns_task(
            asyncio.current_task()
        ):
            return await self._evaluator.evaluate(cell, self.glbls)
        return await self._evaluator.evaluate(
            cell, self.glbls, body=self._scheduler.cell_body()
        )

    async def run(
        self, cell_id: CellId_t, *, cell: CellImpl | None = None
    ) -> RunResult:
        """Run a cell."""
        if self.debugger is not None:
            last_tb = self.debugger._last_tracebacks.pop(cell_id, None)
            if last_tb == self.debugger._last_traceback:
                self.debugger._last_traceback = None

        if cell is None:
            cell = self.graph.cells[cell_id]
        raw_result = await self.evaluate_interruptible(cell)
        if isinstance(raw_result.exception, MarimoRescheduleError):
            raise raw_result.exception
        run_result = self._finalize_run_result(raw_result, cell)

        # Mark as interrupted if the cell raised a MarimoInterrupt
        # Set here since failed async can also trigger an Interrupt.
        if isinstance(run_result.exception, MarimoInterrupt):
            self.interrupted = True

        self._update_debugger_state(run_result, cell_id)

        if run_result.exception is not None:
            self.exceptions[cell_id] = run_result.exception

        return run_result

    def _finalize_run_result(
        self, raw_result: RunResult, cell: CellImpl
    ) -> RunResult:
        """Classify the Evaluator's RunResult and apply Runner side effects."""
        cell_id = cell.cell_id
        exc = raw_result.exception
        if exc is None:
            return raw_result
        if not isinstance(exc, BaseException):
            return raw_result

        if isinstance(exc, asyncio.exceptions.CancelledError):
            if self.interrupted:
                # The interrupt handler cancelled the cell. A sync cell and
                # a body that took the interrupt directly print nothing, so
                # neither does this path.
                return RunResult(output=None, exception=MarimoInterrupt())
            # Drop the two marimo frames above user code (the evaluator's
            # `await execute_cell_async` and the executor's `await eval`)
            # before surfacing as MarimoInterrupt.
            _strip_frame(exc, 2)
            tmpio = io.StringIO()
            traceback.print_exception(
                type(exc), exc, exc.__traceback__, file=tmpio
            )
            tmpio.seek(0)
            write_traceback(tmpio.read(), code=cell.code)
            return RunResult(output=None, exception=MarimoInterrupt())

        # Should cover all cell runtime exceptions.
        if isinstance(exc, MarimoRuntimeException):
            # Unwrap the user exception and upgrade a raw NameError to
            # MarimoMissingRefError when the missing name is defined
            # elsewhere in the graph.
            unwrapped_exception = unwrap_user_exception(exc, self.graph)

            # Interrupts are sometimes sent multiple times; in particular,
            # it appears that polars forwards interrupts, so interrupting
            # pl.read_parquet() causes two interrupts to be sent instead of one
            # on macOS. This try/except is here to catch that extra
            # interrupt.
            #
            # TODO(akshayka): Find a less brittle way of handling interrupts.
            try:
                run_result, unwrapped_exception = (
                    self._run_result_from_exception(
                        None, unwrapped_exception, cell_id
                    )
                )
            except KeyboardInterrupt:
                run_result = RunResult(
                    output=None, exception=MarimoInterrupt()
                )

            if (
                should_show_traceback(run_result.exception)
                and unwrapped_exception is not None
            ):
                write_traceback(
                    format_exception(unwrapped_exception), code=cell.code
                )
            return run_result

        # Anything else escaping the Evaluator is unexpected.
        LOGGER.error(f"Unexpected error type: {exc}")
        tmpio = io.StringIO()
        traceback.print_exception(
            type(exc), exc, exc.__traceback__, file=tmpio
        )
        tmpio.seek(0)
        write_traceback(tmpio.read(), code=cell.code)
        return RunResult(output=None, exception=UnknownError(f"{exc}"))

    def _update_debugger_state(
        self, run_result: RunResult, cell_id: CellId_t
    ) -> None:
        """Skip marimo frames in the debugger and stash the cell's traceback."""
        # if a debugger is active, force it to skip past marimo code.
        try:
            # Bdb defines the botframe attribute and sets it to non-None
            # when it starts up
            if self.debugger is not None:
                if (
                    hasattr(self.debugger, "botframe")
                    and self.debugger.botframe is not None
                ):
                    self.debugger.set_continue()
                # Hold on to this information for debugging postmortem etc.
                if run_result.exception is not None and hasattr(
                    run_result.exception, "__traceback__"
                ):
                    tb = run_result.exception.__traceback__
                    if isinstance(tb, TracebackType):
                        self.debugger._last_traceback = tb
                        self.debugger._last_tracebacks[cell_id] = tb
        except Exception as debugger_error:
            # This has never been hit, but just in case -- don't want
            # to crash the kernel.
            LOGGER.error(
                """Internal marimo error. Please copy this message and
                paste it in a GitHub issue:

                https://github.com/marimo-team/marimo/issues

                An exception raised attempting to continue debugger (%s).
                """,
                debugger_error,
            )

    def _get_blamed_cell(
        self, e: MarimoMissingRefError
    ) -> tuple[str, CellId_t | None]:
        ref = e.ref
        blamed_cell = None
        try:
            (blamed_cell, *_) = self.graph.get_defining_cells(ref)
        except (KeyError, ValueError):
            # The reference is not found anywhere else in the graph
            # but it might be private
            ref, var_cell_id = unmangle_local(ref)
            if var_cell_id:
                blamed_cell = var_cell_id
        return ref, blamed_cell

    def _find_first_blocked_missing_ref(
        self, cell_id: CellId_t
    ) -> CellId_t | None:
        """Return the first out-of-run ancestor still in a stopped/errored state."""
        cell = self.graph.cells[cell_id]
        for ref in cell.refs:
            if ref in self.glbls:
                # The reference is already available
                continue
            for defining_cell_id in self.graph.get_defining_cells(ref):
                if defining_cell_id in self._selected_ids:
                    # The defining cell is part of this run
                    continue
                defining_cell = self.graph.cells[defining_cell_id]
                if defining_cell.run_result_status == "exception":
                    return defining_cell_id
        return None

    def _run_post_execution_hooks(
        self,
        cell: CellImpl,
        ctx: PostExecutionHookContext,
        run_result: RunResult,
    ) -> None:
        for post_hook in self._hooks.post_execution_hooks:
            try:
                post_hook(cell, ctx, run_result)
            except KeyboardInterrupt:
                self.interrupted = True
                LOGGER.info(
                    "Cell %s interrupted during post-execution hook",
                    cell.cell_id,
                )

    def _finalize_cell(
        self,
        cell: CellImpl,
        ctx: PostExecutionHookContext,
        run_result: RunResult,
    ) -> None:
        # Cleanup must complete even if interrupted after updating local
        # state but before broadcasting it to the frontend.
        while True:
            try:
                for finalize in self._hooks.finalization_hooks:
                    finalize(cell, ctx, run_result)
                return
            except KeyboardInterrupt:
                self.interrupted = True

    def _take_attempt(self, cell_id: CellId_t) -> ExecutionAttempt:
        """The attempt planned for the cell, or a new one.

        Planned when a run was dispatched, this one or the outer run a
        nested command came from. The planner replaces an attempt whose
        source has changed since. A cell that reaches its turn without an
        attempt, requeued for a rerun, is planned now.
        """
        planned = self._executions.pop(cell_id, None)
        return self._plan_execution(cell_id, planned)

    async def run_cell(self, cell_id: CellId_t) -> RunResult:
        """One scheduler task owns the entire attempt, including cleanup."""
        cell = take_scheduled_cell(cell_id) or self.graph.cells[cell_id]
        if self.cancelled(cell_id):
            cell.set_run_result_status("cancelled")
            cell.set_runtime_state("idle")
            return RunResult(output=None, exception=asyncio.CancelledError())
        # A nested command can consume the outer planned attempt and
        # supersede its source. Its replacement is a fresh attempt.
        if (
            cell_id not in self._executions
            and cell_id in self._selected_ids
            and cell_id not in self._started
        ):
            cell = self.graph.cells[cell_id]
        execution = self._take_attempt(cell_id)
        with execution.activate():
            try:
                if self._get_inputs is not None:
                    execution.depends_on = self._get_inputs(cell)
                self._started[cell_id] = next(self._clock)
                execution.start()
                return await self._run_one_in_context(cell)
            except MarimoRescheduleError as signal:
                for cid in signal.cells_to_rerun:
                    self.graph.cells[cid].set_runtime_state("queued")
                raise
            finally:
                execution.finish()
                self._finished[cell_id] = next(self._clock)

    async def _run_one_in_context(self, cell: CellImpl) -> RunResult:
        cell_id = cell.cell_id
        run_result = None
        try:
            for pre_hook in self._hooks.pre_execution_hooks:
                pre_hook(cell, self._pre_exec_ctx)
            LOGGER.debug("Running cell %s", cell_id)
            with (
                self.execution_context(cell_id)
                if self.execution_context is not None
                else nullcontext()
            ) as exc_ctx:
                run_result = await self.run(cell_id, cell=cell)
                if exc_ctx is not None:
                    run_result.accumulated_output = exc_ctx.output
                self._run_post_execution_hooks(
                    cell, self._post_exec_ctx, run_result
                )
                return run_result
        except KeyboardInterrupt:
            self.interrupted = True
            run_result = RunResult(output=None, exception=MarimoInterrupt())
            return run_result
        except MarimoRescheduleError:
            raise
        except BaseException as exc:
            if run_result is None:
                run_result = RunResult(output=None, exception=exc)
            raise
        finally:
            # Restore the native descriptors before flushing and publishing idle.
            if run_result is not None:
                self._finalize_cell(cell, self._post_exec_ctx, run_result)

    async def run_all(
        self, disabled_cells: frozenset[CellId_t] | None = None
    ) -> None:
        from marimo._runtime.runner.hook_context import (
            PostExecutionHookContext,
            PreExecutionHookContext,
            PreparationHookContext,
        )

        if disabled_cells is None:
            disabled_cells = self.graph.disabled_cells()
        prep_ctx = PreparationHookContext(
            disabled_cells=disabled_cells,
            graph=self.graph,
            execution_mode=self.execution_mode,
            cells_to_run=self.cells_to_run,
        )
        LOGGER.debug("Running preparation hooks")
        for prep_hook in self._hooks.preparation_hooks:
            prep_hook(prep_ctx)

        self._pre_exec_ctx = PreExecutionHookContext(
            graph=self.graph,
            execution_mode=self.execution_mode,
        )
        all_temporaries: frozenset[str] = (
            frozenset().union(
                *(cell.temporaries for cell in self.graph.cells.values())
            )
            if self.graph.cells
            else frozenset()
        )
        self._post_exec_ctx = PostExecutionHookContext(
            graph=self.graph,
            glbls=self.glbls,
            execution_context=self.execution_context,
            exceptions=self.exceptions,
            cancelled_cells=self.cancelled_cells,
            all_temporaries=all_temporaries,
            should_broadcast_data=_should_broadcast_data(),
            user_config=self.user_config,
        )

        # Publish before prescan so an interrupt there reaches this pass.
        self._scheduler.interrupted = False
        with active_scheduler(self._scheduler):
            try:
                await self._dispatch_runnable(disabled_cells)
            except KeyboardInterrupt:
                self._scheduler.cancel_all()
                LOGGER.info("Runner interrupted via SIGINT")
            finally:
                self._interrupted = self._scheduler.interrupted
                if self._remaining is None:
                    cancelled = self._scheduler.cancelled_cells
                    for cause in cancelled:
                        self._cancelled.add(cause, cancelled[cause])
                self._remaining = tuple(self.cells_to_run)
                self._finish()

    def _finish(self) -> None:
        from marimo._runtime.runner.hook_context import OnFinishHookContext

        if self.interrupted:
            # Sent from normal control flow, not from the SIGINT handler.
            # The handler can run nested inside itself and must not take
            # the stream lock that this broadcast needs.
            broadcast_notification(InterruptedNotification())

        # Interrupted and cancelled cells share one attempt across the
        # finish hooks, which may report more than one error for a cell.
        skipped = set(self.cells_to_run).union(
            *(self.cancelled_cells[cid] for cid in self.cancelled_cells)
        )
        attempts = {
            cell_id: self._take_attempt(cell_id) for cell_id in sorted(skipped)
        }
        finish_ctx = OnFinishHookContext(
            graph=self.graph,
            cells_to_run=self.cells_to_run,
            interrupted=self.interrupted,
            cancelled_cells=self.cancelled_cells,
            exceptions=self.exceptions,
            execution_ids={
                cid: execution.id for cid, execution in attempts.items()
            },
        )
        LOGGER.debug("Running on_finish hooks")
        for finish_hook in self._hooks.on_finish_hooks:
            finish_hook(finish_ctx)
        for execution in attempts.values():
            if self._get_inputs is not None:
                execution.depends_on = self._get_inputs(
                    self.graph.cells[execution.cell_id]
                )
            execution.finish()

    async def _dispatch_runnable(
        self, disabled_cells: frozenset[CellId_t]
    ) -> None:
        runnable: list[CellId_t] = []
        for index, cell_id in enumerate(self._selected):
            if self._scheduler.interrupted:
                runnable.extend(self._selected[index:])
                break
            LOGGER.debug("Cell runner processing %s", cell_id)
            cell = self.graph.cells[cell_id]

            blocked_ancestor_id = self._find_first_blocked_missing_ref(cell_id)
            if blocked_ancestor_id is not None:
                # Cancel cell_id and descendants before the check below.
                LOGGER.debug(
                    "%s cancelled: ancestor %s still stopped",
                    cell_id,
                    blocked_ancestor_id,
                )
                if blocked_ancestor_id not in self.exceptions:
                    # TODO (jlehuen): We wouldn't have to create this MarimoStopError if those were stored directly
                    # in CellImpl.exception. See: marimo._runtime.runner.hooks_post_execution._set_run_result_status
                    self.exceptions[blocked_ancestor_id] = self.graph.cells[
                        blocked_ancestor_id
                    ].exception or MarimoStopError(None)
                pending = {cell_id} | {
                    cid
                    for cid in dataflow.transitive_closure(
                        self.graph, {cell_id}, inclusive=False
                    )
                    if cid in self._selected_ids
                }
                for cid in pending:
                    self.graph.cells[cid].set_run_result_status("cancelled")
                self.cancelled_cells.add(blocked_ancestor_id, pending)

            # Update run result status for cells that won't run.
            #
            # Hack: frontend sets status to queued on run, so we also have to
            # set runtime_state to get FE to transition.
            if self.cancelled(cell_id):
                LOGGER.debug("%s cancelled", cell_id)
                cell.set_run_result_status("cancelled")
                cell.set_runtime_state("idle")
                continue
            if cell.config.disabled:
                LOGGER.debug("%s disabled", cell_id)
                cell.set_run_result_status("disabled")
                cell.set_runtime_state("idle")
                continue
            if cell_id in disabled_cells:
                LOGGER.debug("%s disabled transitively", cell_id)
                cell.set_run_result_status("disabled")
                cell.set_runtime_state("disabled-transitively")
                continue
            runnable.append(cell_id)

        if self._scheduler.interrupted:
            self._remaining = runnable
            return

        relevant = dataflow.transitive_closure(
            self.graph, set(runnable), children=False
        )
        self._scheduler.submit(
            runnable,
            roots=frozenset(self.roots),
            cells={cid: self.graph.cells[cid] for cid in relevant},
            parents={
                cid: frozenset(self.graph.parents[cid]) for cid in relevant
            },
        )
        self._remaining = None
        # The stream shows the whole run queued before its first cell starts.
        for cell_id in runnable:
            if cell_id not in self._executions:
                self._executions[cell_id] = self._plan_execution(cell_id, None)

        async for batch in self._scheduler.batch():
            for cell_id in batch:
                self._scheduler.start_task(cell_id, self.run_cell(cell_id))
