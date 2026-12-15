# Copyright 2026 Marimo. All rights reserved.
"""Queue + cancellation invariants for SequentialScheduler."""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from marimo._ast.compiler import compile_cell
from marimo._runtime.runner.result import RunResult
from marimo._runtime.runner.scheduler import SequentialScheduler
from marimo._types.ids import CellId_t


def _empty_graph() -> MagicMock:
    """A graph whose transitive_closure returns just the input cell."""
    g = MagicMock()
    g.cells = {}
    return g


def test_pending_and_pop_cell_fifo() -> None:
    cells = [CellId_t("a"), CellId_t("b"), CellId_t("c")]
    sched = SequentialScheduler(cells, graph=_empty_graph())

    assert sched.pending() is True
    assert sched.pop_cell() == "a"
    assert sched.pop_cell() == "b"
    assert sched.pop_cell() == "c"
    assert sched.pending() is False


def test_interrupted_blocks_pending() -> None:
    sched = SequentialScheduler([CellId_t("a")], graph=_empty_graph())

    assert sched.pending() is True
    sched.interrupted = True
    assert sched.pending() is False


def test_cancel_marks_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Mock graph: transitive_closure returns just the cell itself, no
    # descendants. Cell registered in graph.cells so set_run_result_status
    # has a target.
    g = MagicMock()
    cid = CellId_t("a")
    cell_mock = MagicMock()
    g.cells = {cid: cell_mock}

    def fake_closure(graph: object, roots: set[CellId_t]) -> set[CellId_t]:
        del graph
        return set(roots)

    monkeypatch.setattr(
        "marimo._runtime.dataflow.transitive_closure", fake_closure
    )
    sched = SequentialScheduler([cid], graph=g)
    assert sched.cancelled(cid) is False
    sched.cancel(cid)
    assert sched.cancelled(cid) is True
    cell_mock.set_run_result_status.assert_called_with("cancelled")


def test_requeue_for_rerun_moves_producer_ahead_of_queued_consumer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A producer already queued *behind* the consumer is moved to the head
    so it runs before the consumer's retry — not left stranded behind it
    (which would re-trip on the stale value forever)."""
    p, c, y = CellId_t("P"), CellId_t("C"), CellId_t("Y")

    def fake_topo(graph: object, cells: set[CellId_t]) -> list[CellId_t]:
        del graph
        return [cid for cid in (p, c) if cid in cells]  # producer first

    monkeypatch.setattr("marimo._runtime.dataflow.topological_sort", fake_topo)
    # Consumer C is the current (popped) cell, not in the queue; producer P
    # is already queued, behind Y.
    sched = SequentialScheduler([y, p], graph=_empty_graph())
    sched.requeue_for_rerun({p, c})
    assert list(sched.cells_to_run) == [p, c, y]


def test_requeue_for_rerun_no_duplicate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A requeued cell already in the queue is moved, not duplicated."""
    p, c = CellId_t("P"), CellId_t("C")

    def fake_topo(graph: object, cells: set[CellId_t]) -> list[CellId_t]:
        del graph
        return [cid for cid in (p, c) if cid in cells]

    monkeypatch.setattr("marimo._runtime.dataflow.topological_sort", fake_topo)
    sched = SequentialScheduler([c], graph=_empty_graph())
    sched.requeue_for_rerun({p, c})
    queued = list(sched.cells_to_run)
    assert queued == [p, c]
    assert queued.count(c) == 1


def test_requeue_for_rerun_uncancels_stranded_descendants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Requeuing a raiser (without its descendants in the rerun set, as
    `cells_to_rerun = self | producers` does) must not leave the descendants
    it previously cancelled stuck in the cancelled set."""
    r, d = CellId_t("R"), CellId_t("D")
    g = MagicMock()
    g.cells = {r: MagicMock(), d: MagicMock()}

    def fake_closure(graph: object, roots: set[CellId_t]) -> set[CellId_t]:
        del graph, roots
        return {r, d}  # cancelling R also cancels descendant D

    def fake_topo(graph: object, cells: set[CellId_t]) -> list[CellId_t]:
        del graph
        return [cid for cid in (r, d) if cid in cells]

    monkeypatch.setattr(
        "marimo._runtime.dataflow.transitive_closure", fake_closure
    )
    monkeypatch.setattr("marimo._runtime.dataflow.topological_sort", fake_topo)

    sched = SequentialScheduler([r, d], graph=g)
    sched.cancel(r)
    assert sched.cancelled(r) is True
    assert sched.cancelled(d) is True

    # Rerun set contains only the raiser, not descendant D.
    sched.requeue_for_rerun({r})
    assert sched.cancelled(r) is False
    assert sched.cancelled(d) is False


def _submit(sched: SequentialScheduler, *ids: CellId_t) -> None:
    sched.submit(
        ids,
        roots=frozenset(ids),
        cells={cid: compile_cell("pass", cell_id=cid) for cid in ids},
        parents={cid: frozenset() for cid in ids},
    )


async def test_batch_yields_singletons() -> None:
    sched = SequentialScheduler()
    cells = [CellId_t("a"), CellId_t("b"), CellId_t("c")]
    _submit(sched, *cells)
    batches = []
    finished: list[CellId_t] = []

    async def run(cid: CellId_t) -> RunResult:
        assert sched.owns_task(asyncio.current_task())
        finished.append(cid)
        return RunResult(output=None, exception=None)

    async for batch in sched.batch():
        assert finished == cells[: len(batches)]
        batches.append(list(batch))
        for cell_id in batch:
            sched.start_task(cell_id, run(cell_id))
    assert batches == [["a"], ["b"], ["c"]]
    assert finished == cells


async def test_batch_respects_interrupt() -> None:
    sched = SequentialScheduler()
    cells = [CellId_t("a"), CellId_t("b"), CellId_t("c")]
    _submit(sched, *cells)
    iterator = sched.batch()
    assert list(await anext(iterator)) == ["a"]
    sched.interrupted = True
    remaining = [batch async for batch in iterator]
    assert remaining == []
    assert list(sched.cells_to_run) == cells


@pytest.mark.skipif(
    not hasattr(asyncio, "eager_task_factory"), reason="Requires Python 3.12"
)
async def test_eager_body_starts_only_after_registration() -> None:
    sched = SequentialScheduler()
    cid = CellId_t("a")
    _submit(sched, cid)
    started = False

    async def body() -> RunResult:
        nonlocal started
        assert sched.owns_task(asyncio.current_task())
        started = True
        return RunResult(output=None, exception=None)

    loop = asyncio.get_running_loop()
    previous = loop.get_task_factory()
    try:
        loop.set_task_factory(asyncio.eager_task_factory)
        async for batch in sched.batch():
            assert batch == (cid,)
            sched.start_task(cid, body())
            assert not started
    finally:
        loop.set_task_factory(previous)
    assert started


async def test_dispatch_cancellation_drains_body_cleanup() -> None:
    sched = SequentialScheduler()
    cid = CellId_t("a")
    _submit(sched, cid)
    started = asyncio.Event()
    cleaned = asyncio.Event()

    async def body() -> RunResult:
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            cleaned.set()
        return RunResult(output=None, exception=None)

    async def dispatch() -> None:
        async for batch in sched.batch():
            assert batch == (cid,)
            sched.start_task(cid, body())

    task = asyncio.create_task(dispatch())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cleaned.is_set()
    assert not sched.has_active_tasks()


async def test_explicit_rerun_does_not_inherit_a_failed_dependency() -> None:
    sched = SequentialScheduler()
    a, b = CellId_t("a"), CellId_t("b")
    cells = {
        a: compile_cell("x = 1", cell_id=a),
        b: compile_cell("y = x", cell_id=b),
    }
    attempts: list[CellId_t] = []

    def submit() -> None:
        sched.submit(
            [a, b],
            roots=frozenset({a, b}),
            cells=cells,
            parents={a: frozenset(), b: frozenset({a})},
        )

    async def body(cid: CellId_t) -> RunResult:
        attempts.append(cid)
        assert not sched.cancelled(cid)
        if len(attempts) == 1:
            submit()
            return RunResult(output=None, exception=ValueError())
        return RunResult(output=None, exception=None)

    submit()
    async for batch in sched.batch():
        for cid in batch:
            sched.start_task(cid, body(cid))
    assert attempts == [a, a, b]
    assert sched.cancelled_cells[a] == {b}
