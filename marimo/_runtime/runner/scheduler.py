# Copyright 2026 Marimo. All rights reserved.
"""Dispatch resolved cell submissions on the kernel event loop."""

from __future__ import annotations

import asyncio
import weakref
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from graphlib import TopologicalSorter
from typing import TYPE_CHECKING, Any, Protocol

from marimo._runtime import dataflow
from marimo._runtime.context.types import safe_get_context
from marimo._runtime.control_flow import MarimoInterrupt
from marimo._runtime.exceptions import MarimoRescheduleError
from marimo._runtime.runner.hook_context import CancelledCells

if TYPE_CHECKING:
    from collections.abc import (
        AsyncIterator,
        Coroutine,
        Iterator,
        Mapping,
        Sequence,
    )
    from contextlib import AbstractContextManager

    from marimo._ast.cell import CellImpl
    from marimo._runtime.context.kernel_context import KernelRuntimeContext
    from marimo._runtime.dataflow import DirectedGraph
    from marimo._runtime.runner.result import RunResult
    from marimo._types.ids import CellId_t


def _kernel_context() -> KernelRuntimeContext | None:
    from marimo._runtime.context.kernel_context import KernelRuntimeContext

    ctx = safe_get_context()
    return ctx if isinstance(ctx, KernelRuntimeContext) else None


@dataclass(frozen=True)
class CellBody:
    """The scheduler and cell task whose body a task is executing."""

    scheduler: weakref.ref[Scheduler]
    task: asyncio.Task[Any]


class Scheduler(Protocol):
    interrupted: bool

    def submit(
        self,
        runnable: Sequence[CellId_t],
        *,
        roots: frozenset[CellId_t],
        cells: Mapping[CellId_t, CellImpl],
        parents: Mapping[CellId_t, frozenset[CellId_t]],
    ) -> None: ...
    def batch(self) -> AsyncIterator[tuple[CellId_t, ...]]: ...
    def start_task(
        self, cell_id: CellId_t, coro: Coroutine[Any, Any, RunResult]
    ) -> None: ...
    @property
    def cells_to_run(self) -> Sequence[CellId_t]: ...
    @property
    def cancelled_cells(self) -> CancelledCells: ...
    def cancel(self, cell_id: CellId_t) -> None: ...
    def cancelled(self, cell_id: CellId_t) -> bool: ...
    def cancel_all(self) -> None: ...
    def has_active_tasks(self) -> bool: ...
    def owns_task(self, task: asyncio.Task[Any] | None) -> bool: ...
    def cell_body(self) -> AbstractContextManager[None]: ...
    def interrupt_current_task(self) -> type[BaseException] | None: ...


@contextmanager
def active_scheduler(scheduler: Scheduler) -> Iterator[None]:
    """Route interrupts during prescan and dispatch, including nested runs."""
    ctx = _kernel_context()
    if ctx is None:
        yield
        return
    previous = ctx._active_scheduler
    ctx._active_scheduler = scheduler
    try:
        yield
    finally:
        ctx._active_scheduler = previous


@dataclass(frozen=True)
class _Submission:
    cells: dict[CellId_t, CellImpl]
    parents: dict[CellId_t, frozenset[CellId_t]]


@dataclass(eq=False)
class _Work:
    """An explicit rerun has its own identity, even for the same code."""

    cell_id: CellId_t
    submission: _Submission
    pending: int = 0
    blocked: bool = False
    dependents: set[_Work] = field(default_factory=set)
    writes: frozenset[str] = field(init=False)

    def __post_init__(self) -> None:
        cell = self.cell
        self.writes = frozenset(
            cell.defs | cell.temporaries | cell.deleted_refs
        )

    def wait_for(self, producer: _Work) -> None:
        if self not in producer.dependents:
            self.pending += 1
            producer.dependents.add(self)

    @property
    def cell(self) -> CellImpl:
        return self.submission.cells[self.cell_id]


# The dispatch loop passes IDs. A task inherits its reserved definition
# at creation, and consumes it before any child tasks or nested runs start.
_scheduled_cell: ContextVar[CellImpl | None] = ContextVar(
    "scheduled_cell", default=None
)


def take_scheduled_cell(cell_id: CellId_t) -> CellImpl | None:
    cell = _scheduled_cell.get()
    _scheduled_cell.set(None)
    return cell if cell is not None and cell.cell_id == cell_id else None


class SequentialScheduler:
    """One kernel's queue. Keep entries in request order until completion."""

    def __init__(
        self,
        cells_to_run: Sequence[CellId_t] = (),
        graph: DirectedGraph | None = None,
    ) -> None:
        self._cells_to_run = deque(cells_to_run)
        self._graph = graph
        self._work: list[_Work] = []
        self._definitions: dict[CellId_t, frozenset[str]] = {}
        self._reserved: dict[CellId_t, _Work] = {}
        self._active: dict[CellId_t, asyncio.Task[RunResult]] = {}
        self._registering = False
        self._changed = asyncio.Event()
        self._cancelled = CancelledCells()
        self._interrupted = False
        self._settled = False

    def pending(self) -> bool:
        return not self._interrupted and len(self._cells_to_run) > 0

    def pop_cell(self) -> CellId_t:
        return self._cells_to_run.popleft()

    def requeue_for_rerun(self, cells: set[CellId_t]) -> None:
        """Reschedules by putting `cells` back at the head of the queue.

        Un-cancels each cell and prepends them in **topological order**
        so the next `batch()` yields producers first.
        """
        assert self._graph is not None
        ordered = dataflow.topological_sort(self._graph, cells)
        # appendleft reverses, so iterate back-to-front to land the
        # topologically-first cell at the head of the queue.
        for cid in reversed(ordered):
            self._cancelled.discard(cid)
            # remove() is a no-op-safe O(n) scan. This also prevents the cell
            # appearing twice in the queue.
            if cid in self._cells_to_run:
                self._cells_to_run.remove(cid)
            self._cells_to_run.appendleft(cid)

    def submit(
        self,
        runnable: Sequence[CellId_t],
        *,
        roots: frozenset[CellId_t],
        cells: Mapping[CellId_t, CellImpl],
        parents: Mapping[CellId_t, frozenset[CellId_t]],
    ) -> None:
        if self._settled:
            self._reset_pass()
        # Preserve the runtime status containers shared with the graph, but
        # freeze the analysis, including producers needed only on a cache retry.
        snapshot = _Submission(
            {
                cid: replace(
                    cell,
                    refs=cell.refs.copy(),
                    defs=cell.defs.copy(),
                    temporaries=cell.temporaries.copy(),
                    deleted_refs=cell.deleted_refs.copy(),
                )
                for cid, cell in cells.items()
            },
            {cid: frozenset(ids) for cid, ids in parents.items()},
        )
        latest = {
            item.cell_id: item for item in self._work if not item.blocked
        }
        added: list[_Work] = []
        for cid in runnable:
            previous = latest.get(cid)
            if (
                cid not in roots
                and previous is not None
                and previous.cell.code == snapshot.cells[cid].code
            ):
                continue
            latest[cid] = item = _Work(cid, snapshot)
            # Replacing a definition can delete an old name before the new
            # source writes anything. Earlier readers protect those names too.
            item.writes |= self._definitions.get(cid, frozenset())
            self._definitions[cid] = frozenset(
                item.cell.defs | item.cell.temporaries
            )
            added.append(item)
        for item in added:
            for parent in snapshot.parents[item.cell_id]:
                if parent in latest:
                    item.wait_for(latest[parent])
                elif (
                    parent in snapshot.cells
                    and parent not in self._definitions
                ):
                    source = snapshot.cells[parent]
                    self._definitions[parent] = frozenset(
                        source.defs | source.temporaries
                    )
        self._work.extend(added)
        self._changed.set()

    @property
    def cells_to_run(self) -> Sequence[CellId_t]:
        if self._graph is not None:
            return self._cells_to_run
        return [
            item.cell_id
            for item in self._work
            if self._reserved.get(item.cell_id) is not item
            or item.cell_id not in self._active
        ]

    @property
    def cancelled_cells(self) -> CancelledCells:
        return self._cancelled

    @property
    def interrupted(self) -> bool:
        return self._interrupted

    @interrupted.setter
    def interrupted(self, value: bool) -> None:
        self._interrupted = value
        self._changed.set()

    def cancelled(self, cell_id: CellId_t) -> bool:
        # Finish hooks retain all causes, even for an earlier attempt with
        # this ID. A new reservation has its own producer edges.
        if item := self._reserved.get(cell_id):
            return item.blocked
        return cell_id in self._cancelled

    def cancel(self, cell_id: CellId_t) -> None:
        """Only failed producer edges propagate. A later write can still run."""
        if self._graph is not None:
            descendants = dataflow.transitive_closure(
                self._graph, {cell_id}
            ).intersection(self._cells_to_run)
            self._cancelled.add(cell_id, descendants)
            for cid in descendants:
                self._graph.cells[cid].set_run_result_status("cancelled")
            return
        failed = self._reserved.get(cell_id)
        if failed is None:
            return
        # Keep each producer's edges until it settles. A skipped join can
        # report multiple causes, all on the same planned attempt.
        blocked: set[_Work] = set()
        pending = list(failed.dependents)
        while pending:
            child = pending.pop()
            if child not in blocked:
                blocked.add(child)
                pending.extend(child.dependents)
        if blocked:
            self._cancelled.add(cell_id, {item.cell_id for item in blocked})
            for item in blocked:
                item.blocked = True
                item.cell.set_run_result_status("cancelled")
        self._changed.set()

    def _retry(self, item: _Work, ids: set[CellId_t]) -> None:
        snapshot = item.submission
        producers = ids - {item.cell_id}
        order = TopologicalSorter(
            {cid: snapshot.parents[cid] & producers for cid in producers}
        ).static_order()
        # Regeneration belongs to the original read. A later explicit write
        # cannot replace this producer or move ahead of that read.
        index = self._work.index(item)
        for i, earlier in enumerate(self._work[:index]):
            if producers & earlier.submission.parents[earlier.cell_id]:
                index = i
                break
        latest = {
            work.cell_id: work
            for work in self._work[:index]
            if not work.blocked
        }
        for cid in order:
            if cid in latest:
                continue
            producer = _Work(cid, snapshot)
            for parent in snapshot.parents[cid]:
                if parent in latest:
                    producer.wait_for(latest[parent])
            self._work.insert(index, producer)
            index += 1
            latest[cid] = producer
        for cid in producers:
            item.wait_for(latest[cid])

    def _reserve(self) -> tuple[CellId_t, ...]:
        if self._reserved:
            return ()
        item = self._work[0]
        if item.pending:
            return ()
        self._reserved[item.cell_id] = item
        return (item.cell_id,)

    def start_task(
        self, cell_id: CellId_t, coro: Coroutine[Any, Any, RunResult]
    ) -> None:
        if self.interrupted:
            coro.close()
            return
        if cell_id not in self._reserved or cell_id in self._active:
            coro.close()
            raise RuntimeError(f"Cell {cell_id} was not reserved")
        # An eager task factory can enter the coroutine inside create_task.
        # Don't run a hook or a body until interrupt routing can find its task.
        registered: asyncio.Future[None] = (
            asyncio.get_running_loop().create_future()
        )

        async def run() -> RunResult:
            await registered
            _scheduled_cell.set(self._reserved[cell_id].cell)
            return await coro

        def on_done(task: asyncio.Task[RunResult]) -> None:
            if task.cancelled():
                coro.close()
            self._changed.set()

        self._registering = True
        try:
            task = asyncio.create_task(run())
            self._active[cell_id] = task
            task.add_done_callback(on_done)
            registered.set_result(None)
            if self.interrupted:
                task.cancel()
        finally:
            self._registering = False

    def _observe(self, cid: CellId_t, task: asyncio.Task[RunResult]) -> None:
        item = self._reserved[cid]
        del self._active[cid]
        try:
            try:
                result = task.result()
            except MarimoRescheduleError as signal:
                self._retry(item, signal.cells_to_rerun)
                return
            except asyncio.CancelledError:
                self.cancel_all()
                return
            except BaseException:
                self._work.remove(item)
                raise
            self._work.remove(item)
            if result.success():
                for child in item.dependents:
                    child.pending -= 1
            else:
                self.cancel(cid)
                if isinstance(result.exception, MarimoInterrupt):
                    self.cancel_all()
        finally:
            del self._reserved[cid]

    async def batch(self) -> AsyncIterator[tuple[CellId_t, ...]]:
        failure: BaseException | None = None
        try:
            while self._work:
                self._changed.clear()
                for cid, task in list(self._active.items()):
                    if task.done():
                        try:
                            self._observe(cid, task)
                        except BaseException as exc:
                            if failure is None:
                                failure = exc
                if failure is not None:
                    # Already started siblings finish their own cleanup.
                    if not self._active:
                        self.interrupted = True
                        raise failure
                    await self._changed.wait()
                    continue
                if not self.interrupted:
                    # Until its turn, a cancelled join can also be interrupted.
                    while self._work and self._work[0].blocked:
                        self._work.pop(0)
                if not self._work:
                    break
                if not self.interrupted:
                    ready = self._reserve()
                    if ready:
                        yield ready
                        continue
                    if not self._reserved:
                        raise RuntimeError(
                            f"Unsatisfied dependencies: {self.cells_to_run}"
                        )
                elif not self._active:
                    break
                await self._changed.wait()
        finally:
            if self._active:
                self.cancel_all()
                await asyncio.wait(self._active.values())
                for cid, task in list(self._active.items()):
                    try:
                        self._observe(cid, task)
                    except BaseException:
                        # Preserve the original exception during shutdown.
                        pass
            self._settled = True

    def has_active_tasks(self) -> bool:
        return self._registering or any(
            not t.done() for t in self._active.values()
        )

    def owns_task(self, task: asyncio.Task[Any] | None) -> bool:
        """Whether `task` is a cell task that this scheduler started."""
        return task is not None and task in self._active.values()

    @contextmanager
    def cell_body(self) -> Iterator[None]:
        """Mark the current task as executing a cell body of this scheduler.

        The marker is a `ContextVar` on the kernel context, so a task that
        starts inside the body inherits it. Without a kernel context nothing
        is recorded, because only the kernel's interrupt handler reads it.
        """
        ctx = _kernel_context()
        if ctx is None:
            yield
            return
        owner = asyncio.current_task()
        assert owner is not None
        # A weak reference, so a long-lived task that a body started does
        # not keep a finished run's graph and task table alive.
        token = ctx._running_cell_body.set(CellBody(weakref.ref(self), owner))
        try:
            yield
        finally:
            ctx._running_cell_body.reset(token)

    def interrupt_current_task(self) -> type[BaseException] | None:
        """Halt this run from the current task and return what to raise there.

        Returns `MarimoInterrupt` when the current task is executing a cell
        body of this run, `CancelledError` when the current task is one that
        such a body started, and `None` when the signal arrived anywhere
        else, including in a task left over from a cell that already ended.
        """
        ctx = _kernel_context()
        task = asyncio.current_task()
        body = ctx._running_cell_body.get() if ctx is not None else None
        if (
            task is None
            or body is None
            or body.scheduler() is not self
            or body.task.done()
        ):
            return None
        self._interrupt(except_task=body.task)
        if task is body.task:
            # Raise into the body as in a sync cell. A cancel would take
            # effect only at the body's next `await`, and it would also cut
            # the cell's cleanup short at its first `await`.
            return MarimoInterrupt
        # A `KeyboardInterrupt` that escapes a child task stops the event
        # loop, so the child gets a cancellation. The cell's own task is
        # cancelled as well, because `gather` can return the child's
        # cancellation as a value and a task group ignores it. Cancelling
        # the cell now also cancels its other children through `gather` or
        # the task group.
        body.task.cancel()
        return asyncio.CancelledError

    def cancel_all(self) -> None:
        self._interrupt(except_task=None)

    def _interrupt(self, except_task: asyncio.Task[Any] | None) -> None:
        self.interrupted = True
        for task in list(self._active.values()):
            if task is except_task or task.done():
                continue
            # A plain cancel from a signal handler may leave select() asleep.
            task.get_loop().call_soon_threadsafe(task.cancel)

    def _reset_pass(self) -> None:
        self._settled = False
        self._work.clear()
        self._definitions.clear()
        self._reserved.clear()
        self._interrupted = False
        self._cancelled = CancelledCells()
        self._changed = asyncio.Event()


class AsyncScheduler(SequentialScheduler):
    """Dispatch independent attempts cooperatively on the kernel event loop."""

    def __init__(self, max_concurrency: int | None = None) -> None:
        if max_concurrency is not None and max_concurrency < 1:
            raise ValueError("max_concurrency must be positive")
        super().__init__()
        self._max_concurrency = max_concurrency

    def _reserve(self) -> tuple[CellId_t, ...]:
        ready: list[CellId_t] = []
        seen: set[CellId_t] = set()
        reads: set[str] = set()
        writes: set[str] = set()
        # A retry can be inserted before an already active reader.
        for active in self._reserved.values():
            reads.update(active.cell.refs)
            writes.update(active.writes)
            seen.add(active.cell_id)
        for item in self._work:
            if (
                self._max_concurrency is not None
                and len(self._reserved) >= self._max_concurrency
            ):
                break
            if item.blocked:
                continue
            cid = item.cell_id
            if (
                cid not in seen
                and not item.pending
                and item.writes.isdisjoint(reads)
                and item.writes.isdisjoint(writes)
                and writes.isdisjoint(item.cell.refs)
            ):
                self._reserved[cid] = item
                ready.append(cid)
            # Even a queued reader waiting on another producer needs the
            # current value. A later conflicting write must wait its turn.
            seen.add(cid)
            reads.update(item.cell.refs)
            writes.update(item.writes)
        return tuple(ready)
