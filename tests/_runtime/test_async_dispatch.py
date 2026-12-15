# Copyright 2026 Marimo. All rights reserved.
"""Event-driven checks for cooperative dispatch and shared attempts."""

from __future__ import annotations

import asyncio
import signal
import sys
from typing import TYPE_CHECKING

import pytest

from marimo._ast.compiler import compile_cell
from marimo._config.config_schema import MarimoConfig
from marimo._messaging.context import EXECUTION_CTX
from marimo._messaging.notification import (
    CompletedRunNotification,
    ExecutionNotification,
)
from marimo._runtime.commands import ExecuteCellCommand, ExecuteCellsCommand
from marimo._runtime.context import get_context
from marimo._runtime.exceptions import MarimoRescheduleError
from marimo._runtime.handlers import construct_interrupt_handler
from marimo._runtime.kernel_request_handlers import KernelRequestHandlers
from marimo._runtime.runner.result import RunResult
from marimo._runtime.runner.scheduler import (
    AsyncScheduler,
    SequentialScheduler,
    take_scheduled_cell,
)
from marimo._types.ids import CellId_t
from tests._runtime._helpers.session import mocked_kernel_session
from tests.conftest import MockedKernel

if TYPE_CHECKING:
    from marimo._ast.cell import CellImpl
    from marimo._runtime.runner.hook_context import PostExecutionHookContext
    from marimo._runtime.runtime import Kernel


def _request(name: str, code: str) -> ExecuteCellCommand:
    return ExecuteCellCommand(cell_id=CellId_t(name), code=code)


@pytest.mark.parametrize(
    ("experimental", "expected"),
    [
        ({}, SequentialScheduler),
        ({"async_scheduler": False}, SequentialScheduler),
        ({"async_scheduler": True}, AsyncScheduler),
    ],
)
async def test_experimental_scheduler_selection(
    experimental: dict[str, bool], expected: type[SequentialScheduler]
) -> None:
    config = MarimoConfig.from_dict({"experimental": experimental})
    with mocked_kernel_session(user_config=config) as session:
        # AsyncScheduler subclasses SequentialScheduler.
        assert type(session.kernel._scheduler) is expected


@pytest.mark.parametrize("capacity", [2, 3])
async def test_later_submission_and_single_producer_progress(
    k: Kernel, capacity: int
) -> None:
    k._scheduler = scheduler = AsyncScheduler(max_concurrency=capacity)
    a_started, b_started, release_a, release_b = (
        asyncio.Event() for _ in range(4)
    )
    k.globals.update(
        a_started=a_started,
        b_started=b_started,
        release_a=release_a,
        release_b=release_b,
    )
    d = CellId_t("D")
    k.mutate_graph(
        [_request(d, "independent = 42")], [], cells_starting_stale={d}
    )
    finished = {cid: asyncio.Event() for cid in "ABCDE"}

    def finish(
        cell: CellImpl, _ctx: PostExecutionHookContext, result: RunResult
    ) -> None:
        assert result.success()
        finished[cell.cell_id].set()

    k._hooks.add_finalization(finish)
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        tasks.create_task(
            k.run(
                [
                    _request(
                        "A", "a_started.set()\nawait release_a.wait()\nx = 10"
                    ),
                    _request(
                        "B", "b_started.set()\nawait release_b.wait()\ny = 2"
                    ),
                    _request("C", "doubled = 2 * x"),
                    _request("E", "total = x + y"),
                ]
            )
        )
        await a_started.wait()
        await b_started.wait()
        assert k.graph.cells[d].stale
        assert not any(event.is_set() for event in finished.values())
        scheduler.submit(
            [d],
            roots=frozenset({d}),
            cells={d: k.graph.cells[d]},
            parents={d: frozenset()},
        )
        if capacity == 3:
            await finished[d].wait()
            assert k.globals["independent"] == 42
        else:
            assert not finished[d].is_set()
        release_a.set()
        await finished["C"].wait()
        await finished[d].wait()
        assert k.globals["doubled"] == 20
        assert not finished["B"].is_set()
        assert not finished["E"].is_set()
        release_b.set()
    assert k.globals["total"] == 12
    assert all(event.is_set() for event in finished.values())


@pytest.mark.parametrize("mode", ["autorun", "lazy"])
async def test_overlapping_state_reader_finishes_before_command(
    mode: str,
) -> None:
    mocked = MockedKernel.open(reactive_mode=mode)
    try:
        k = mocked.k
        k._scheduler = AsyncScheduler()
        await k.run(
            [
                _request(
                    "setup",
                    "import marimo as mo\nget_value, set_value = mo.state(0)",
                )
            ]
        )
        seen: list[int] = []
        k.globals.update(
            reader_entered=asyncio.Event(), updated=asyncio.Event(), seen=seen
        )
        mocked.stream.messages.clear()
        async with asyncio.timeout(5):
            await KernelRequestHandlers(k)._handle_execute_multiple(
                ExecuteCellsCommand(
                    run_id="state",
                    execution_requests=[
                        _request(
                            "setter",
                            "await reader_entered.wait()\nset_value(1)\nupdated.set()",
                        ),
                        _request(
                            "reader",
                            "seen.append(get_value())\nreader_entered.set()\nawait updated.wait()",
                        ),
                    ],
                )
            )
        assert seen == ([0, 1] if mode == "autorun" else [0])
        assert k.graph.cells[CellId_t("reader")].stale == (mode == "lazy")
        messages = mocked.stream.operations
        completions = [
            msg
            for msg in messages
            if isinstance(msg, CompletedRunNotification)
        ]
        assert completions == [messages[-1]]
        assert completions[0].run_id == "state"
    finally:
        mocked.teardown()


async def test_output_owner_survives_sibling_exit_and_child_tasks(
    mocked_kernel: MockedKernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    k = mocked_kernel.k
    k._scheduler = AsyncScheduler()
    a_done = asyncio.Event()
    k.globals.update(b_entered=asyncio.Event(), a_done=a_done, asyncio=asyncio)
    writes: list[tuple[str, str, str]] = []

    def capture(data: str, mimetype: str) -> int:
        del mimetype
        if data.strip():
            execution = EXECUTION_CTX.get()
            assert execution is not None
            assert (
                get_context().cell_id == k.stream.cell_id == execution.cell_id
            )
            writes.append((data, execution.cell_id, execution.id))
        return len(data)

    def finish(
        cell: CellImpl, _ctx: PostExecutionHookContext, _result: RunResult
    ) -> None:
        if cell.cell_id == "A":
            a_done.set()

    async def child(text: str) -> None:
        print(text)

    monkeypatch.setattr(mocked_kernel.stdout, "_write_with_mimetype", capture)
    k._hooks.add_finalization(finish)
    k.globals["child"] = child
    original = sys.stdout
    async with asyncio.timeout(5):
        await k.run(
            [
                _request(
                    "A",
                    "await b_entered.wait()\nawait asyncio.create_task(child('a'))\nraise ValueError('a')",
                ),
                _request(
                    "B",
                    "print('before')\nb_entered.set()\nawait a_done.wait()\nawait asyncio.create_task(child('after'))",
                ),
            ]
        )
    attempts = {
        msg.cell_id: msg.execution_id
        for msg in mocked_kernel.stream.operations
        if isinstance(msg, ExecutionNotification) and msg.phase == "completed"
    }
    assert writes == [
        ("before", "B", attempts["B"]),
        ("a", "A", attempts["A"]),
        ("after", "B", attempts["B"]),
    ]
    assert [
        k.graph.cells[CellId_t(cid)].run_result_status for cid in "AB"
    ] == ["exception", "success"]
    assert all(cell.runtime_state == "idle" for cell in k.graph.cells.values())
    assert sys.stdout is original
    assert k.stream.cell_id is None


async def test_cache_retry_shares_an_omitted_producer() -> None:
    scheduler = AsyncScheduler()
    a, b, c = (CellId_t(cid) for cid in "ABC")
    cells = {
        a: compile_cell("x = 1", cell_id=a),
        b: compile_cell("y = x", cell_id=b),
        c: compile_cell("z = x", cell_id=c),
    }
    scheduler.submit(
        [b, c],
        roots=frozenset({b, c}),
        cells=cells,
        parents={a: frozenset(), b: frozenset({a}), c: frozenset({a})},
    )
    batches: list[tuple[CellId_t, ...]] = []
    retried: set[CellId_t] = set()

    async def run(cid: CellId_t) -> RunResult:
        if cid != a and cid not in retried:
            retried.add(cid)
            raise MarimoRescheduleError(cells_to_rerun={a, cid})
        return RunResult(output=None, exception=None)

    async with asyncio.timeout(5):
        async for batch in scheduler.batch():
            batches.append(batch)
            for cid in batch:
                scheduler.start_task(cid, run(cid))
    assert batches == [(b, c), (a,), (b, c)]


async def test_python_thread_falls_back_to_the_inner_live_redirect(
    mocked_kernel: MockedKernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    k = mocked_kernel.k
    k._scheduler = AsyncScheduler()
    writes = []
    original = sys.stdout

    def capture(data: str, mimetype: str) -> int:
        del mimetype
        if data.strip():
            writes.append((k.stream.cell_id, data))
        return len(data)

    monkeypatch.setattr(mocked_kernel.stdout, "_write_with_mimetype", capture)
    k.globals.update(started=asyncio.Event(), release=asyncio.Event())
    async with asyncio.timeout(5):
        await k.run(
            [
                _request(
                    "A",
                    "started.set()\nawait release.wait()\nprint('resumed')",
                ),
                _request(
                    "B",
                    "import threading\nawait started.wait()\nt = threading.Thread(target=lambda: print('from thread'))\nt.start()\nt.join()\nrelease.set()",
                ),
            ]
        )
    assert writes == [("B", "from thread"), ("A", "resumed")]
    assert k.stream.cell_id is None
    assert sys.stdout is original


async def test_request_order_protects_queued_reader_from_a_replacement() -> (
    None
):
    scheduler = AsyncScheduler(max_concurrency=3)
    a, z, b, c, d = (CellId_t(cid) for cid in "AZBCD")
    cells = {
        cid: compile_cell(code, cell_id=cid)
        for cid, code in [
            (a, "x = 10"),
            (z, "z = 1"),
            (b, "result = x + z"),
            (c, "copy = x"),
            (d, "independent = True"),
        ]
    }
    parents = {
        a: frozenset(),
        z: frozenset(),
        b: frozenset({a, z}),
        c: frozenset({a}),
        d: frozenset(),
    }
    scheduler.submit(
        [a, z, b], roots=frozenset({b}), cells=cells, parents=parents
    )
    scheduler.submit(
        [a, c], roots=frozenset({c}), cells=cells, parents=parents
    )
    cells[a] = compile_cell("replacement = 42", cell_id=a)
    cells[b].refs.clear()
    release_z = asyncio.Event()
    ran: list[str] = []

    async def run(cid: CellId_t) -> RunResult:
        cell = take_scheduled_cell(cid)
        assert cell is not None
        if cid == z:
            await release_z.wait()
        if cid == c:
            scheduler.submit(
                [a, d], roots=frozenset({a, d}), cells=cells, parents=parents
            )
        if cid == d:
            release_z.set()
        ran.append(cell.code)
        return RunResult(output=None, exception=None)

    async with asyncio.timeout(5):
        async for batch in scheduler.batch():
            for cid in batch:
                scheduler.start_task(cid, run(cid))
    assert ran == [
        "x = 10",
        "copy = x",
        "independent = True",
        "z = 1",
        "result = x + z",
        "replacement = 42",
    ]


async def test_internal_error_drains_started_attempts_before_propagating() -> (
    None
):
    scheduler = AsyncScheduler(max_concurrency=2)
    a, b, c = ids = [CellId_t(cid) for cid in "ABC"]
    scheduler.submit(
        ids,
        roots=frozenset(ids),
        cells={cid: compile_cell("pass", cell_id=cid) for cid in ids},
        parents={cid: frozenset() for cid in ids},
    )
    entered = asyncio.Event()
    failed = asyncio.Event()
    release = asyncio.Event()
    finished: list[CellId_t] = []

    async def body(cid: CellId_t) -> RunResult:
        if cid == a:
            await entered.wait()
            failed.set()
            raise RuntimeError("internal error")
        entered.set()
        await release.wait()
        finished.append(cid)
        return RunResult(output=None, exception=None)

    async def dispatch() -> None:
        async for batch in scheduler.batch():
            assert batch == (a, b)
            for cid in batch:
                scheduler.start_task(cid, body(cid))

    async with asyncio.timeout(5):
        task = asyncio.create_task(dispatch())
        await failed.wait()
        assert not task.done()
        release.set()
        with pytest.raises(RuntimeError, match="internal error"):
            await task
    assert finished == [b]
    assert list(scheduler.cells_to_run) == [c]
    assert not scheduler.has_active_tasks()


@pytest.mark.parametrize("access", ["defs", "temporaries", "deleted_refs"])
async def test_shared_readers_protect_their_names_until_both_finish(
    access: str,
) -> None:
    scheduler = AsyncScheduler()
    a, b, c = ids = [CellId_t(cid) for cid in "ABC"]
    cells = {
        a: compile_cell("x", cell_id=a),
        b: compile_cell("x", cell_id=b),
        c: compile_cell("pass", cell_id=c),
    }
    writes: set[str] = getattr(cells[c], access)
    writes.add("x")
    scheduler.submit(
        ids,
        roots=frozenset(ids),
        cells=cells,
        parents={cid: frozenset() for cid in ids},
    )
    writes.clear()
    started = {a: asyncio.Event(), b: asyncio.Event()}
    batches = []

    async def run(cid: CellId_t) -> RunResult:
        if cid != c:
            started[cid].set()
            await started[b if cid == a else a].wait()
        return RunResult(output=None, exception=None)

    async with asyncio.timeout(5):
        async for batch in scheduler.batch():
            batches.append(batch)
            for cid in batch:
                scheduler.start_task(cid, run(cid))
    assert batches == [(a, b), (c,)]


async def test_interrupt_drains_siblings_and_skips_join(
    mocked_kernel: MockedKernel,
) -> None:
    k = mocked_kernel.k
    k._scheduler = AsyncScheduler()
    entered = {name: asyncio.Event() for name in ("a", "b")}
    cleaned: set[str] = set()

    async def wait(name: str) -> int:
        entered[name].set()
        try:
            await asyncio.Event().wait()
            return 1
        finally:
            cleaned.add(name)

    k.globals["wait"] = wait
    command = ExecuteCellsCommand(
        run_id="overlap",
        execution_requests=[
            _request("a", "x = await wait('a')"),
            _request("b", "y = await wait('b')"),
            _request("join", "total = x + y"),
        ],
    )
    async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
        tasks.create_task(k.handle_message(command))
        for event in entered.values():
            await event.wait()
        construct_interrupt_handler()(signal.SIGINT, None)

    assert cleaned == {"a", "b"}
    assert not k._scheduler.has_active_tasks()
    operations = mocked_kernel.stream.operations
    assert [
        op.phase
        for op in operations
        if isinstance(op, ExecutionNotification) and op.cell_id == "join"
    ] == ["planned", "completed"]
    assert [
        (op.run_id, op.outcome)
        for op in operations
        if isinstance(op, CompletedRunNotification)
    ] == [("overlap", "interrupted")]
