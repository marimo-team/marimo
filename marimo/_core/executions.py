# Copyright 2026 Marimo. All rights reserved.
"""Runs, cell results, and their outputs."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from msgspec.structs import replace

from marimo._core import backend as be, protocol
from marimo._core.errors import Conflict, NoRuntime, NotFound
from marimo._core.stream import utcnow

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from datetime import datetime

    from marimo._core.document import DocumentCell


@dataclass(frozen=True)
class CellExecution:
    """A completed cell execution with its items and bound variables.

    Its source may be older than the cell's current source.
    """

    execution: protocol.Execution
    outputs: tuple[protocol.Console, ...] = ()
    variables: tuple[protocol.Variable, ...] = ()
    output: protocol.Output | None = None


@dataclass
class _Run:
    """A run in progress or retained by a cell result."""

    run: protocol.Run
    request_id: str | None = None
    executions: set[protocol.ExecutionId] = field(default_factory=set)
    # Cell executions replaced while the run was in progress, and whether
    # each succeeded. A successful run cannot have replaced a failure.
    retired: dict[protocol.ExecutionId, bool] = field(default_factory=dict)


@dataclass
class _Result:
    """A current execution and its items."""

    execution: protocol.Execution
    outputs: dict[protocol.ItemId, protocol.Console] = field(
        default_factory=dict
    )
    variables: dict[protocol.ItemId, protocol.Variable] = field(
        default_factory=dict
    )
    inputs: dict[protocol.ItemId, protocol.Input] = field(default_factory=dict)
    output: protocol.Output | None = None

    def items(
        self,
    ) -> list[protocol.Output | protocol.Console]:
        own = [] if self.output is None else [self.output]
        return [*own, *self.outputs.values()]


@dataclass(frozen=True)
class Removed:
    """A current record that a transition removed."""

    record_type: type[
        protocol.Execution | protocol.Console | protocol.Variable
    ]
    id: str
    run_id: protocol.RunId | None


@dataclass(frozen=True)
class InputChanged:
    """An input update, routable even when its execution is released."""

    input: protocol.Input
    run_id: protocol.RunId | None


@dataclass(frozen=True)
class Released:
    """A run to release after applying its preceding changes.

    Releasing emits no event. Earlier changes still use the run's request ID.
    """

    run_id: protocol.RunId


Record = (
    protocol.Run
    | protocol.Execution
    | protocol.Output
    | protocol.Console
    | protocol.Variable
    | protocol.Input
)
Change = Record | Removed | Released | InputChanged


def _settled(outcome: protocol.ExecutionOutcome | None) -> bool:
    """Whether an outcome lets its run succeed: a value, or a skip by design."""
    return isinstance(
        outcome, (protocol.SucceededOutcome, protocol.ExecutionSkippedOutcome)
    )


def _completed(
    run: protocol.Run,
    ending: be.RunEnding,
    now: datetime,
    message: str | None = None,
) -> protocol.Run:
    outcome: protocol.RunOutcome
    if ending == "succeeded":
        outcome = protocol.SucceededOutcome()
    elif ending == "failed":
        outcome = protocol.RunFailedOutcome(message=message)
    else:
        outcome = protocol.CancelledOutcome()
    started_at = (
        None
        if isinstance(run.state, protocol.RunQueued)
        else run.state.started_at
    )
    return replace(
        run,
        state=protocol.RunCompleted(
            started_at=started_at, completed_at=now, outcome=outcome
        ),
    )


def _outcome(
    execution: protocol.Execution,
) -> protocol.ExecutionOutcome | None:
    state = execution.state
    return (
        state.outcome
        if isinstance(state, protocol.ExecutionCompleted)
        else None
    )


def _ended(
    execution: protocol.Execution,
    outcome: protocol.ExecutionOutcome,
    now: datetime,
    depends_on: dict[str, protocol.Revision | None] | None = None,
) -> protocol.Execution:
    state = execution.state
    return replace(
        execution,
        state=protocol.ExecutionCompleted(
            started_at=state.started_at
            if isinstance(state, protocol.ExecutionRunning)
            else None,
            completed_at=now,
            outcome=outcome,
            depends_on=depends_on or {},
        ),
    )


class Executions:
    """Runs in progress and each cell's current result.

    Cell results remain until replaced or removed. Scratch executions
    leave when their run completes.
    """

    def __init__(self) -> None:
        self._runs: dict[protocol.RunId, _Run] = {}
        self._results: dict[protocol.ExecutionId, _Result] = {}
        self._cells: dict[protocol.CellId, protocol.ExecutionId] = {}
        self._previous: dict[protocol.CellId, protocol.ExecutionId] = {}

    @classmethod
    def restore(
        cls,
        executions: Mapping[protocol.CellId, CellExecution],
        *,
        cells: Iterable[DocumentCell],
    ) -> Executions:
        """Restore completed executions for cells in the document.

        Execution and item IDs must be unique. Each item must belong
        to its containing execution.
        """
        known = {cell.id for cell in cells}
        restored = cls()
        item_ids: set[protocol.ItemId] = set()
        for cell_id, retained in deepcopy(dict(executions)).items():
            execution = retained.execution
            if execution.cell_id != cell_id:
                raise ValueError(
                    "results must belong to their containing cell"
                )
            if cell_id not in known:
                raise ValueError(
                    f"result for cell {cell_id} not in the document"
                )
            outputs = sorted(retained.outputs, key=lambda item: item.seq)
            items: list[
                protocol.Output | protocol.Console | protocol.Variable
            ] = [
                *([] if retained.output is None else [retained.output]),
                *outputs,
                *retained.variables,
            ]
            if not isinstance(execution.state, protocol.ExecutionCompleted):
                raise ValueError(
                    "initial results must be completed executions"
                )
            if execution.id in restored._results:
                raise ValueError("initial execution ids must be unique")
            if any(item.execution_id != execution.id for item in items):
                raise ValueError("result items must belong to their execution")
            if len({item.id for item in items}) != len(items):
                raise ValueError("result item ids must be unique")
            if item_ids.intersection(item.id for item in items):
                raise ValueError("result item ids must be unique across cells")
            item_ids.update(item.id for item in items)
            restored._results[execution.id] = _Result(
                execution,
                {item.id: item for item in outputs},
                {item.id: item for item in retained.variables},
                output=retained.output,
            )
            restored._cells[cell_id] = execution.id
        return restored

    # ---- reads ---------------------------------------------------------

    def execution(
        self, execution_id: protocol.ExecutionId
    ) -> protocol.Execution | None:
        result = self._results.get(execution_id)
        return result.execution if result is not None else None

    def current(self, cell_id: protocol.CellId) -> CellExecution | None:
        """A copy of the cell's completed result, or `None` while it runs."""
        execution_id = self._cells.get(cell_id, self._previous.get(cell_id))
        current = (
            self._results.get(execution_id)
            if execution_id is not None
            else None
        )
        if current is None or not isinstance(
            current.execution.state, protocol.ExecutionCompleted
        ):
            return None
        return deepcopy(
            CellExecution(
                current.execution,
                tuple(current.outputs.values()),
                tuple(current.variables.values()),
                current.output,
            )
        )

    def run(self, run_id: protocol.RunId) -> protocol.Run | None:
        tracked = self._runs.get(run_id)
        return tracked.run if tracked is not None else None

    def active(self) -> protocol.Run | None:
        """The oldest unfinished run, if any."""
        return next(
            (
                tracked.run
                for tracked in self._runs.values()
                if not isinstance(tracked.run.state, protocol.RunCompleted)
            ),
            None,
        )

    def _records(self) -> list[Record]:
        """Return detached current records, including unfinished executions."""
        return deepcopy(
            [
                *(tracked.run for tracked in self._runs.values()),
                *(result.execution for result in self._results.values()),
                *(
                    item
                    for result in self._results.values()
                    for item in (
                        *result.items(),
                        *result.variables.values(),
                        *result.inputs.values(),
                    )
                ),
            ]
        )

    def run_id_of(
        self, change: Record | Removed | InputChanged
    ) -> protocol.RunId | None:
        """Resolve a record or removal to the run it belongs to."""
        if isinstance(change, protocol.Run):
            return change.id
        if isinstance(change, (protocol.Execution, Removed, InputChanged)):
            return change.run_id
        return self._results[change.execution_id].execution.run_id

    def request_id(self, run_id: protocol.RunId | None) -> str | None:
        """The request behind a run still tracked."""
        tracked = self._runs.get(run_id) if run_id is not None else None
        return tracked.request_id if tracked is not None else None

    def snapshot_request(self, run_id: protocol.RunId | None) -> str | None:
        """The request behind a run still in progress."""
        tracked = self._runs.get(run_id) if run_id is not None else None
        if tracked is not None and not isinstance(
            tracked.run.state, protocol.RunCompleted
        ):
            return tracked.request_id
        return None

    # ---- transitions ---------------------------------------------------

    def pending_input(self, input_id: protocol.ItemId) -> protocol.Input:
        for result in self._results.values():
            if (item := result.inputs.get(input_id)) is not None:
                if item.status != "pending":
                    raise Conflict(f"input {input_id} is {item.status}.")
                return item
        raise NotFound(f"no input {input_id}.")

    def answer(self, item: protocol.Input) -> protocol.Input:
        answered = replace(item, status="answered")
        self._results[item.execution_id].inputs[item.id] = answered
        return answered

    @staticmethod
    def _cancel_inputs(result: _Result) -> list[InputChanged]:
        cancelled = [
            replace(item, status="cancelled")
            for item in result.inputs.values()
            if item.status == "pending"
        ]
        result.inputs.update((item.id, item) for item in cancelled)
        return [
            InputChanged(item, result.execution.run_id) for item in cancelled
        ]

    def cancel_inputs(
        self, run_id: protocol.RunId | None = None
    ) -> list[InputChanged]:
        return [
            item
            for result in self._results.values()
            if run_id is None or result.execution.run_id == run_id
            for item in self._cancel_inputs(result)
        ]

    def begin(self, run: protocol.Run, request_id: str) -> list[Change]:
        """Track a run the notebook requested."""
        self._runs[run.id] = _Run(run, request_id)
        return [run]

    def release(self, run_id: protocol.RunId) -> None:
        """Stop tracking a released run."""
        del self._runs[run_id]

    def remove_cell(self, cell_id: protocol.CellId) -> list[Change]:
        """Remove a deleted cell's result.

        An active execution stays until its run completes.
        """
        execution_id = self._cells.pop(cell_id, None)
        if execution_id is not None and isinstance(
            self._results[execution_id].execution.state,
            protocol.ExecutionCompleted,
        ):
            return self._retire_execution(execution_id)
        return self._retire_previous(cell_id)

    def observe(
        self, msg: be.Message, runtime: protocol.Runtime | None
    ) -> list[Change]:
        """Apply a backend update and return its changes in publication order."""
        changes: list[Change] = []
        match msg:
            case be.Scheduled(run_id=run_id, origin=origin):
                if run_id not in self._runs:
                    runtime = self._require(runtime)
                    changes.append(
                        self._set_run(
                            protocol.Run(
                                id=run_id,
                                notebook_id=runtime.notebook_id,
                                runtime_id=runtime.id,
                                origin=origin,
                                created_at=utcnow(),
                                state=protocol.RunQueued(),
                            )
                        )
                    )
            case be.Planned(run_id=run_id, executions=planned):
                changes.extend(self._observe_planned(run_id, planned, runtime))
            case be.Started(execution_id=execution_id):
                changes.extend(self._observe_started(execution_id))
            case be.Completed(
                execution_id=execution_id,
                outcome=outcome,
                depends_on=depends_on,
            ):
                if (
                    result := self._results.get(execution_id)
                ) is not None and not isinstance(
                    result.execution.state, protocol.ExecutionCompleted
                ):
                    changes.extend(
                        self._complete(
                            result, outcome, utcnow(), dict(depends_on)
                        )
                    )
            case be.ConsoleCleared(execution_id=execution_id):
                if (result := self._results.get(execution_id)) is not None:
                    changes.extend(
                        Removed(type(item), item.id, result.execution.run_id)
                        for item in result.outputs.values()
                    )
                    result.outputs.clear()
            case be.Produced(item=item, exempt_cell=exempt_cell):
                if (
                    result := self._results.get(item.execution_id)
                ) is not None:
                    if isinstance(item, protocol.Input):
                        if (
                            not isinstance(
                                result.execution.state,
                                protocol.ExecutionRunning,
                            )
                            or item.id in result.inputs
                            or item.status != "pending"
                        ):
                            return []
                        result.inputs[item.id] = item
                    elif isinstance(item, protocol.Variable):
                        cell_id = result.execution.cell_id
                        if (
                            cell_id is None
                            or self._previous.get(cell_id) == item.execution_id
                        ):
                            return []
                        previous = result.variables.get(item.id)
                        result.variables[item.id] = item
                        if exempt_cell is not None and previous is not None:
                            return [
                                item,
                                *self._keep_current(
                                    exempt_cell, previous.revision, item
                                ),
                            ]
                    else:
                        result.outputs[item.id] = item
                    changes.append(item)
            case be.Unbound(execution_id=execution_id, name=name):
                if (result := self._results.get(execution_id)) is not None:
                    for item in tuple(result.variables.values()):
                        if item.name == name:
                            del result.variables[item.id]
                            changes.append(
                                Removed(
                                    protocol.Variable,
                                    item.id,
                                    result.execution.run_id,
                                )
                            )
            case be.Displayed(execution_id=execution_id, display=display):
                if (
                    result := self._results.get(execution_id)
                ) is not None and not isinstance(
                    result.execution.state, protocol.ExecutionQueued
                ):
                    if display is None and result.output is None:
                        return []
                    result.output = protocol.Output(
                        id=protocol.ItemId(f"{execution_id}:output"),
                        execution_id=execution_id,
                        media=display,
                    )
                    changes.append(result.output)
            case be.Done(run_id=run_id, outcome=outcome, message=message):
                if (
                    tracked := self._runs.get(run_id)
                ) is not None and not isinstance(
                    tracked.run.state, protocol.RunCompleted
                ):
                    members = [
                        self._results[eid].execution
                        for eid in tracked.executions
                    ]
                    if any(
                        not isinstance(
                            execution.state, protocol.ExecutionCompleted
                        )
                        for execution in members
                    ):
                        raise ValueError(
                            "a run cannot complete with unfinished executions"
                        )
                    if outcome == "succeeded" and (
                        not all(tracked.retired.values())
                        or any(
                            not _settled(_outcome(execution))
                            for execution in members
                        )
                    ):
                        raise ValueError(
                            "a successful run cannot contain failed or cancelled executions"
                        )
                    changes.append(
                        self._set_run(
                            _completed(tracked.run, outcome, utcnow(), message)
                        )
                    )
                    tracked.retired.clear()
                    changes.extend(self._finish_run(tracked))
        return changes

    def interrupt(self, *, failure: str | None = None) -> list[Change]:
        """Complete every unfinished execution and run.

        `failure` says why the runs failed, when they did. The execution
        that was running fails with it too, and queued ones are cancelled.
        """
        changes: list[Change] = []
        now = utcnow()
        for result in list(self._results.values()):
            state = result.execution.state
            if not isinstance(state, protocol.ExecutionCompleted):
                ended: protocol.ExecutionOutcome = protocol.CancelledOutcome()
                if failure is not None and isinstance(
                    state, protocol.ExecutionRunning
                ):
                    ended = protocol.ExecutionFailedOutcome(
                        error=protocol.Error(
                            kind="internal",
                            name=None,
                            message=failure,
                            traceback=None,
                            source="marimo",
                            severity="error",
                            range=None,
                            related=(),
                        )
                    )
                changes.extend(self._complete(result, ended, now))
        for tracked in list(self._runs.values()):
            if isinstance(tracked.run.state, protocol.RunCompleted):
                continue
            changes.append(
                self._set_run(
                    _completed(
                        tracked.run,
                        "failed" if failure is not None else "cancelled",
                        now,
                        failure,
                    )
                )
            )
            tracked.retired.clear()
            changes.extend(self._finish_run(tracked))
        return changes

    def clear(self) -> list[Change]:
        """Remove every current execution and release every run."""
        changes: list[Change] = []
        for execution_id in list(self._results):
            changes.append(self._remove_execution(execution_id))
        self._previous.clear()
        changes.extend(Released(run_id) for run_id in self._runs)
        return changes

    # ---- internals -----------------------------------------------------

    @staticmethod
    def _require(runtime: protocol.Runtime | None) -> protocol.Runtime:
        if runtime is None:
            raise NoRuntime("the notebook has no runtime; start one first.")
        return runtime

    def _observe_planned(
        self,
        run_id: protocol.RunId,
        planned: tuple[be.PlannedExecution, ...],
        runtime: protocol.Runtime | None,
    ) -> list[Change]:
        changes: list[Change] = []
        if (tracked := self._runs.get(run_id)) is None or isinstance(
            tracked.run.state, protocol.RunCompleted
        ):
            return []
        runtime = self._require(runtime)
        for entry in planned:
            if entry.id in self._results or entry.id in tracked.retired:
                continue
            cell_id = (
                protocol.CellId(entry.cell_id)
                if entry.cell_id is not None
                else None
            )
            if (
                cell_id is not None
                and (previous := self._cells.get(cell_id)) is not None
            ):
                result = self._results[previous]
                if not isinstance(
                    result.execution.state, protocol.ExecutionCompleted
                ):
                    raise ValueError(
                        "cannot replace an unfinished cell execution"
                    )
                self._previous[cell_id] = previous
                changes.extend(
                    Removed(
                        protocol.Variable, item.id, result.execution.run_id
                    )
                    for item in result.variables.values()
                )
                result.variables.clear()
            changes.append(
                self._set_execution(
                    protocol.Execution(
                        id=entry.id,
                        run_id=run_id,
                        runtime_id=runtime.id,
                        caused_by_id=entry.caused_by_id,
                        cell_id=cell_id,
                        code_fingerprint=protocol.CodeFingerprint(
                            entry.code_fingerprint
                        ),
                        created_at=utcnow(),
                        state=protocol.ExecutionQueued(),
                    )
                )
            )
        return changes

    def _observe_started(
        self, execution_id: protocol.ExecutionId
    ) -> list[Change]:
        changes: list[Change] = []
        result = self._results.get(execution_id)
        if result is None:
            return []
        execution = result.execution
        if not isinstance(execution.state, protocol.ExecutionQueued):
            return []
        now = utcnow()
        execution = replace(
            execution,
            state=protocol.ExecutionRunning(started_at=now),
        )
        assert execution.run_id is not None
        run = self._runs[execution.run_id].run
        if isinstance(run.state, protocol.RunQueued):
            changes.append(
                self._set_run(
                    replace(run, state=protocol.RunRunning(started_at=now))
                )
            )
        changes.append(self._set_execution(execution))
        return changes

    def _set_run(self, run: protocol.Run) -> protocol.Run:
        self._runs.setdefault(run.id, _Run(run)).run = run
        return run

    def _set_execution(
        self, execution: protocol.Execution
    ) -> protocol.Execution:
        result = self._results.get(execution.id)
        if result is None:
            self._results[execution.id] = _Result(execution)
            if execution.cell_id is not None:
                self._cells[execution.cell_id] = execution.id
        else:
            result.execution = execution
        if execution.run_id is not None:
            if (tracked := self._runs.get(execution.run_id)) is not None:
                tracked.executions.add(execution.id)
        return execution

    def _complete(
        self,
        result: _Result,
        outcome: protocol.ExecutionOutcome,
        now: datetime,
        depends_on: dict[str, protocol.Revision | None] | None = None,
    ) -> list[Change]:
        execution = _ended(result.execution, outcome, now, depends_on)
        changes: list[Change] = [
            *self._cancel_inputs(result),
            self._set_execution(execution),
        ]
        cell_id = execution.cell_id
        if (
            cell_id is not None
            and isinstance(outcome, protocol.ExecutionSkippedOutcome)
            and outcome.reason == "superseded"
        ):
            # Carry the retained result forward to the replacement attempt.
            changes.extend(self._retire_execution(execution.id))
        elif cell_id is not None and self._cells.get(cell_id) == execution.id:
            changes.extend(self._retire_previous(cell_id))
        return changes

    def _retire_previous(self, cell_id: protocol.CellId) -> list[Change]:
        previous = self._previous.pop(cell_id, None)
        return self._retire_execution(previous) if previous is not None else []

    def _finish_run(self, tracked: _Run) -> list[Change]:
        """Release completed work that no cell retains."""
        changes: list[Change] = []
        for execution_id in list(tracked.executions):
            execution = self._results[execution_id].execution
            if execution.cell_id is None:
                self._forget_result(execution_id)
            elif execution_id not in (
                self._cells.get(execution.cell_id),
                self._previous.get(execution.cell_id),
            ):
                changes.append(self._remove_execution(execution_id))
        changes.extend(self._prune_run(tracked))
        return changes

    def _prune_run(self, tracked: _Run) -> list[Released]:
        if (
            not isinstance(tracked.run.state, protocol.RunCompleted)
            or tracked.executions
        ):
            return []
        return [Released(tracked.run.id)]

    def _keep_current(
        self,
        cell_id: protocol.CellId,
        previous: protocol.Revision,
        updated: protocol.Variable,
    ) -> list[Change]:
        """Advance a cell's completed result past an update its own code made.

        The input moves only if it held the value's revision before the
        update, so a result that had already missed another update stays
        outdated.
        """
        execution_id = self._cells.get(cell_id)
        result = (
            self._results.get(execution_id)
            if execution_id is not None
            else None
        )
        if (
            result is None
            or previous == updated.revision
            or not isinstance(
                state := result.execution.state, protocol.ExecutionCompleted
            )
            or state.depends_on.get(updated.name) != previous
        ):
            return []
        depends_on = {**state.depends_on, updated.name: updated.revision}
        return [
            self._set_execution(
                replace(
                    result.execution,
                    state=replace(state, depends_on=depends_on),
                )
            )
        ]

    def _retire_execution(
        self, execution_id: protocol.ExecutionId
    ) -> list[Change]:
        """Replace a cell's current execution with a newer one."""
        execution = self._results[execution_id].execution
        if not isinstance(execution.state, protocol.ExecutionCompleted):
            raise ValueError("cannot replace an unfinished cell execution")
        tracked = (
            self._runs.get(execution.run_id)
            if execution.run_id is not None
            else None
        )
        if tracked is not None and not isinstance(
            tracked.run.state, protocol.RunCompleted
        ):
            tracked.retired[execution.id] = _settled(_outcome(execution))
        changes: list[Change] = [self._remove_execution(execution_id)]
        if tracked is not None:
            changes.extend(self._prune_run(tracked))
        return changes

    def _remove_execution(self, execution_id: protocol.ExecutionId) -> Removed:
        run_id = self._results[execution_id].execution.run_id
        self._forget_result(execution_id)
        return Removed(protocol.Execution, execution_id, run_id)

    def _forget_result(self, execution_id: protocol.ExecutionId) -> None:
        result = self._results.pop(execution_id)
        if (
            result.execution.cell_id is not None
            and self._cells.get(result.execution.cell_id) == execution_id
        ):
            del self._cells[result.execution.cell_id]
        if result.execution.run_id is not None:
            if (
                tracked := self._runs.get(result.execution.run_id)
            ) is not None:
                tracked.executions.discard(execution_id)
