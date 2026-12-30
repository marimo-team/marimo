# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import ast
import asyncio
import io
import traceback
from contextlib import nullcontext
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
from marimo._core.protocol import CancelledOutcome, SucceededOutcome
from marimo._dependencies.dependencies import DependencyManager
from marimo._dependencies.errors import ManyModulesNotFoundError
from marimo._loggers import marimo_logger
from marimo._messaging.errors import (
    MarimoExceptionRaisedError,
    MarimoInterruptionError,
    MarimoSQLError,
    UnknownError,
)
from marimo._messaging.notification import (
    AttemptOutcome,
    ExecutionFailure,
    ExecutionSkipped,
    InterruptedNotification,
)
from marimo._messaging.notification_utils import (
    CellNotificationUtils,
    broadcast_notification,
)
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
from marimo._runtime.runner.hooks_on_finish import skipped_outcome
from marimo._runtime.runner.result import RunResult
from marimo._runtime.runner.scheduler import SequentialScheduler
from marimo._sql.error_utils import (
    create_sql_error_from_exception,
    is_sql_parse_error,
)
from marimo._types.globals import MutableGlobals
from marimo._types.ids import CellId_t
from marimo._utils.signals import SigintHandler

LOGGER = marimo_logger()

if TYPE_CHECKING:
    from collections import deque
    from collections.abc import Callable

    from marimo._ast.cell import CellImpl
    from marimo._core.protocol import Revision
    from marimo._runtime.runner.hook_context import PostExecutionHookContext
    from marimo._runtime.runner.hooks import NotebookCellHooks
    from marimo._runtime.state import State


def _evaluation_outcome(result: RunResult) -> AttemptOutcome:
    exc = result.exception
    if isinstance(exc, MarimoRuntimeException) and exc.__cause__ is not None:
        exc = exc.__cause__
    if isinstance(exc, MarimoRescheduleError):
        return ExecutionSkipped("rescheduled")
    if exc is None or isinstance(exc, MarimoStopError):
        return SucceededOutcome()
    if isinstance(exc, (MarimoInterrupt, asyncio.CancelledError)):
        return CancelledOutcome()
    if get_mode() == "run":
        # The display hook supplies the redacted diagnostic if it finishes.
        return ExecutionFailure(UnknownError("Cell execution failed"))
    if not isinstance(exc, BaseException):
        return ExecutionFailure(exc)

    # Formatting the traceback can itself be interrupted. Keep enough
    # information to identify the failure without calling user __str__.
    name = type(exc).__name__
    error = MarimoExceptionRaisedError(
        msg=f"The cell raised {name}",
        exception_type=name,
        raising_cell=None,
    )
    return ExecutionFailure(error)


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
        cells_to_run_list = Runner.compute_cells_to_run(
            self.graph,
            self.roots,
            self.excluded_cells,
            self.execution_mode,
        )

        self._scheduler = SequentialScheduler(cells_to_run_list, self.graph)

        # mapping from cell_id to exception it raised
        self.exceptions: dict[CellId_t, ExceptionOrError] = {}

        # each cell's position in the original run queue
        self._run_position = {
            cell_id: index for index, cell_id in enumerate(cells_to_run_list)
        }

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
    def cells_to_run(self) -> deque[CellId_t]:
        return self._scheduler.cells_to_run

    @property
    def cancelled_cells(self) -> CancelledCells:
        return self._scheduler.cancelled_cells

    @property
    def interrupted(self) -> bool:
        return self._scheduler.interrupted

    @interrupted.setter
    def interrupted(self, value: bool) -> None:
        self._scheduler.interrupted = value

    def cancel(self, cell_id: CellId_t, cause: ExceptionOrError) -> None:
        """Mark a cell (and its descendants) as cancelled."""
        # Finish hooks need the cause even if SIGINT interrupts cancellation.
        self.exceptions[cell_id] = cause
        self._scheduler.cancel(cell_id)

    def cancelled(self, cell_id: CellId_t) -> bool:
        """Return whether a cell has been cancelled."""
        return self._scheduler.cancelled(cell_id)

    def pending(self) -> bool:
        """Whether there are more cells to run."""
        return self._scheduler.pending()

    def _get_run_position(self, cell_id: CellId_t) -> int | None:
        """Position in the original run queue"""
        return self._run_position.get(cell_id, None)

    def _runs_after(self, source: CellId_t, target: CellId_t) -> bool | None:
        """Compare run positions.

        Returns `True` if source runs after target, `False` if target runs
        after source, or `None` if not comparable
        """
        source_pos = self._get_run_position(source)
        target_pos = self._get_run_position(target)
        if source_pos is None or target_pos is None:
            return None
        return source_pos > target_pos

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
                if self._runs_after(source=cid, target=setter_cell_id):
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

    def pop_cell(self) -> CellId_t:
        """Get the next cell to run."""
        return self._scheduler.pop_cell()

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
        """Evaluate `cell`.

        A coroutine cell executes as a task that the scheduler tracks, so
        the SIGINT handler can stop it with `cancel_all`. A plain `await`
        creates no task to cancel.
        """
        if not cell.is_coroutine():
            return await self._evaluator.evaluate(cell, self.glbls)
        coro = self._evaluator.evaluate(
            cell, self.glbls, body=self._scheduler.cell_body()
        )
        try:
            async with self._scheduler.start_task(cell.cell_id, coro) as task:
                return await task
        except asyncio.CancelledError as exc:
            # A SIGINT cancelled the task, either before `start_task`
            # accepted it or during an `await`. Return the error in the
            # result, so that `_finalize_run_result` converts it to
            # `MarimoInterrupt` rather than letting the broad except below
            # catch it.
            return RunResult(output=None, exception=exc)

    async def run(self, cell_id: CellId_t) -> RunResult:
        """Run a cell."""
        cell = self.graph.cells[cell_id]
        return self._process_result(await self._evaluate(cell), cell)

    async def _evaluate(self, cell: CellImpl) -> RunResult:
        cell_id = cell.cell_id
        if self.debugger is not None:
            last_tb = self.debugger._last_tracebacks.pop(cell_id, None)
            if last_tb == self.debugger._last_traceback:
                self.debugger._last_traceback = None

        try:
            return await self.evaluate_interruptible(cell)
        except (KeyboardInterrupt, asyncio.CancelledError) as exc:
            return RunResult(output=None, exception=exc)
        except BaseException:
            LOGGER.exception("Unexpected error during cell evaluation")
            return RunResult(
                output=None, exception=UnknownError("Cell evaluation failed")
            )

    def _process_result(
        self, raw_result: RunResult, cell: CellImpl
    ) -> RunResult:
        cell_id = cell.cell_id
        if isinstance(raw_result.exception, MarimoRescheduleError):
            raise raw_result.exception

        try:
            run_result = self._finalize_run_result(raw_result, cell)
        except BaseException as exc:
            if isinstance(exc, KeyboardInterrupt):
                self.interrupted = True
            else:
                LOGGER.exception("Unexpected error processing cell result")
            # The evaluator already knows what the cell raised. Do not
            # replace it with a second interrupt from error formatting.
            failure = raw_result.exception
            if isinstance(failure, MarimoRuntimeException):
                if failure.__cause__ is not None:
                    failure = failure.__cause__
                self.cancel(cell_id, failure)
            run_result = RunResult(output=raw_result.output, exception=failure)

        # Mark as interrupted if the cell raised a MarimoInterrupt
        # Set here since failed async can also trigger an Interrupt.
        if isinstance(run_result.exception, MarimoInterrupt):
            self.interrupted = True

        if run_result.exception is not None:
            self.exceptions[cell_id] = run_result.exception
        self._update_debugger_state(run_result, cell_id)
        return run_result

    def _finalize_run_result(
        self, raw_result: RunResult, cell: CellImpl
    ) -> RunResult:
        """Classify the Evaluator's RunResult and apply Runner side effects."""
        cell_id = cell.cell_id
        exc = raw_result.exception
        if exc is None or isinstance(exc, MarimoInterrupt):
            return raw_result
        if not isinstance(exc, BaseException):
            # No exception to handle. Cancel descendants and surface the payload
            # as-is.
            self.cancel(cell_id, exc)
            return raw_result

        if isinstance(exc, asyncio.exceptions.CancelledError):
            self.cancel(cell_id, exc)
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

            run_result, unwrapped_exception = self._run_result_from_exception(
                None, unwrapped_exception, cell_id
            )

            # Exceptions trigger cancellation of descendants.
            #
            # TODO(akshayka): A SIGINT during cancel() can interrupt this
            # call, so this should be lifted to a non-interruptible path.
            cause = run_result.exception
            self.cancel(cell_id, cause if cause is not None else exc)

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
        self.cancel(cell_id, exc)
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
                if defining_cell_id in self._run_position:
                    # The defining cell is part of this run
                    continue
                defining_cell = self.graph.cells[defining_cell_id]
                if defining_cell.run_result_status == "exception":
                    return defining_cell_id
                if defining_cell.run_result_status == "cancelled":
                    # Report the original failure, not the skipped definer.
                    cause = defining_cell.cancelled_by
                    if cause is None:
                        return defining_cell_id
                    if cause in self._run_position:
                        continue
                    ancestor = self.graph.cells.get(cause)
                    if ancestor and ancestor.run_result_status == "exception":
                        return cause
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

    async def _run_one(
        self,
        cell_id: CellId_t,
        pre_exec_ctx: Any,
        post_exec_ctx: Any,
    ) -> None:
        cell = self.graph.cells[cell_id]
        result: RunResult | None = None
        outcome: AttemptOutcome | None = None
        execution = self._take_attempt(cell_id)
        try:
            with execution.activate():
                try:
                    if self._get_inputs is not None:
                        execution.depends_on = self._get_inputs(cell)
                    execution.start()
                    for pre_hook in self._hooks.pre_execution_hooks:
                        pre_hook(cell, pre_exec_ctx)
                    LOGGER.debug("Running cell %s", cell_id)

                    with (
                        self.execution_context(cell_id)
                        if self.execution_context is not None
                        else nullcontext()
                    ) as exc_ctx:
                        # Keep the evaluator's result if classification or debugger
                        # bookkeeping is interrupted before returning a result.
                        result = await self._evaluate(cell)
                        outcome = _evaluation_outcome(result)
                        result = self._process_result(result, cell)
                        if exc_ctx is not None:
                            result.accumulated_output = exc_ctx.output
                        self._run_post_execution_hooks(
                            cell, post_exec_ctx, result
                        )
                except KeyboardInterrupt as exc:
                    if self.execution_context is None:
                        raise
                    self.interrupted = True
                    if result is None:
                        result = RunResult(output=None, exception=exc)
                        self.exceptions[cell_id] = exc
                        cell.set_run_result_status("interrupted")
                        CellNotificationUtils.broadcast_error(
                            data=[MarimoInterruptionError()],
                            clear_console=False,
                            cell_id=cell_id,
                            code=cell.code,
                        )
                finally:
                    if result is not None and not isinstance(
                        result.exception, MarimoRescheduleError
                    ):
                        self._finalize_cell(cell, post_exec_ctx, result)
        except (KeyboardInterrupt, asyncio.CancelledError) as exc:
            if result is None:
                result = RunResult(output=None, exception=exc)
            raise
        finally:
            with SigintHandler.defer():
                if result is None:
                    outcome = ExecutionFailure(
                        UnknownError("Cell setup failed")
                    )
                elif outcome is None:
                    outcome = _evaluation_outcome(result)
                elif (
                    isinstance(outcome, ExecutionFailure)
                    and result.diagnostic is not None
                ):
                    outcome = ExecutionFailure(result.diagnostic)
                execution.finish(outcome)

    async def run_all(
        self, disabled_cells: frozenset[CellId_t] | None = None
    ) -> None:
        from marimo._runtime.runner.hook_context import (
            OnFinishHookContext,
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

        pre_exec_ctx = PreExecutionHookContext(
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
        post_exec_ctx = PostExecutionHookContext(
            graph=self.graph,
            glbls=self.glbls,
            execution_context=self.execution_context,
            exceptions=self.exceptions,
            cancelled_cells=self.cancelled_cells,
            all_temporaries=all_temporaries,
            should_broadcast_data=_should_broadcast_data(),
            user_config=self.user_config,
        )

        # `async with self._scheduler` publishes the scheduler on the
        # current context for SIGINT routing — must wrap the prescan
        # too, otherwise an interrupt during a large prescan finds no
        # scheduler and is dropped.
        #
        # `try/except KeyboardInterrupt` catches the raise produced by
        # the sync-path SIGINT handler (which fires between any two
        # bytecodes in the prescan or batch loop). `cancel_all` already
        # ran on the scheduler, so `interrupted` is True and the queue
        # is halted; suppress the raise so `on_finish_hooks` still fire
        # and the kernel control loop doesn't see a `BaseException`.
        async with self._scheduler:
            try:
                await self._dispatch_runnable(
                    pre_exec_ctx, post_exec_ctx, disabled_cells
                )
            except KeyboardInterrupt:
                LOGGER.info("Runner interrupted via SIGINT")

        if self.interrupted:
            # Sent from normal control flow, not from the SIGINT handler.
            # The handler can run nested inside itself and must not take
            # the stream lock that this broadcast needs.
            broadcast_notification(InterruptedNotification())

        # Interrupted and cancelled cells share one attempt across the
        # finish hooks, which may report more than one error for a cell.
        outcomes: dict[CellId_t, AttemptOutcome] = {}
        for ancestor in self.cancelled_cells:
            for cid in self.cancelled_cells[ancestor]:
                if cid not in outcomes:
                    outcomes[cid] = skipped_outcome(
                        ancestor, self.exceptions[ancestor]
                    )
        for cid in self.cells_to_run:
            outcomes.setdefault(cid, CancelledOutcome())
        attempts = {
            cell_id: self._take_attempt(cell_id)
            for cell_id in sorted(outcomes)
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
        try:
            for finish_hook in self._hooks.on_finish_hooks:
                finish_hook(finish_ctx)
            if self._get_inputs is not None:
                for cid, execution in attempts.items():
                    execution.depends_on = self._get_inputs(
                        self.graph.cells[cid]
                    )
        finally:
            # In a nested run, replaying SIGINT between completions would
            # raise into the outer cell and drop the remaining outcomes.
            with SigintHandler.defer():
                for cid, execution in attempts.items():
                    execution.finish(outcomes[cid])

    async def _dispatch_runnable(
        self,
        pre_exec_ctx: Any,
        post_exec_ctx: Any,
        disabled_cells: frozenset[CellId_t],
    ) -> None:
        """Filter the queue then run each runnable cell.

        Prescan iterates a snapshot of `_cells_to_run`, classifies each
        cell, and rebuilds the queue once with only the runnable cells
        (plus the unprocessed tail if a SIGINT lands mid-prescan). The
        live queue therefore always represents "cells still to run" — no
        spurious interrupted entries for filtered cells, and the cell
        being classified when an interrupt lands stays visible. Rebuilding
        in a single `requeue()` avoids the O(n^2) cost of removing each
        filtered cell from the deque one at a time.
        """
        snapshot = list(self._scheduler.cells_to_run)
        runnable: list[CellId_t] = []
        interrupted_at: int | None = None
        for index, cell_id in enumerate(snapshot):
            if self._scheduler.interrupted:
                interrupted_at = index
                break
            LOGGER.debug("Cell runner processing %s", cell_id)
            cell = self.graph.cells[cell_id]

            blocked_ancestor_id = self._find_first_blocked_missing_ref(cell_id)
            if (
                blocked_ancestor_id is not None
                and not self.cancelled_cells.is_cancelled_by(
                    cell_id, blocked_ancestor_id
                )
            ):
                # Cancel cell_id and descendants before the check below.
                LOGGER.debug(
                    "%s cancelled: ancestor %s still stopped",
                    cell_id,
                    blocked_ancestor_id,
                )
                if blocked_ancestor_id not in self.exceptions:
                    failure = self.graph.cells[blocked_ancestor_id].failure
                    self.exceptions[blocked_ancestor_id] = (
                        failure
                        if failure is not None
                        else MarimoStopError(None)
                    )
                pending = {
                    cid
                    for cid in dataflow.transitive_closure(
                        self.graph, {cell_id}
                    )
                    if cid in self._run_position
                }
                for cid in pending:
                    self.graph.cells[cid].set_run_result_status(
                        "cancelled", cancelled_by=blocked_ancestor_id
                    )
                self.cancelled_cells.add(blocked_ancestor_id, pending)

            # Update run result status for cells that won't run.
            #
            # Hack: frontend sets status to queued on run, so we also have to
            # set runtime_state to get FE to transition.
            if self.cancelled(cell_id):
                LOGGER.debug("%s cancelled", cell_id)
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

        # A SIGINT mid-prescan stops classification; keep the unprocessed
        # tail (including the cell we were about to classify) so
        # on_finish_hooks report the correct remaining set.
        if interrupted_at is not None:
            runnable.extend(snapshot[interrupted_at:])
        self._scheduler.requeue(runnable)
        # The stream shows the whole run queued before its first cell starts.
        for cell_id in runnable:
            if cell_id not in self._executions:
                self._executions[cell_id] = self._plan_execution(cell_id, None)

        for batch in self._scheduler.batch():
            for cell_id in batch:
                # Re-check: an earlier cell in this run may have
                # cancelled its descendants while we were dispatching.
                if self.cancelled(cell_id):
                    self.graph.cells[cell_id].set_runtime_state("idle")
                    continue
                try:
                    await self._run_one(cell_id, pre_exec_ctx, post_exec_ctx)
                except MarimoRescheduleError as e:
                    LOGGER.debug(
                        "Reschedule for %s; requeuing %s",
                        cell_id,
                        e.cells_to_rerun,
                    )
                    # Reschedule control signal from a lifecycle.
                    # Move the cell back to queued state, and reschedule for
                    # rerun after the relevant cells have been run.
                    for rerun_id in e.cells_to_rerun:
                        self.graph.cells[rerun_id].set_runtime_state("queued")
                    self._scheduler.requeue_for_rerun(e.cells_to_rerun)
