# Copyright 2026 Marimo. All rights reserved.
"""Execution lifecycles emitted by the kernel."""

from __future__ import annotations

import signal
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from inline_snapshot import snapshot

from marimo._core.protocol import CancelledOutcome, SucceededOutcome
from marimo._messaging.cell_output import CellChannel
from marimo._messaging.errors import (
    MarimoExceptionRaisedError,
    MarimoInternalError,
    UnknownError,
)
from marimo._messaging.notification import (
    ExecutionFailure,
    ExecutionNotification,
    ExecutionSkipped,
    InterruptedNotification,
)
from marimo._messaging.notification_utils import (
    CellNotificationUtils,
    broadcast_notification,
)
from marimo._messaging.serde import serialize_kernel_message
from marimo._runtime.commands import (
    ExecuteCellCommand,
    ExecuteCellsCommand,
    ExecuteScratchpadCommand,
)
from marimo._runtime.execution import ExecutionAttempt
from marimo._runtime.handlers import construct_interrupt_handler
from marimo._runtime.kernel_request_handlers import KernelRequestHandlers
from marimo._runtime.runner.cell_runner import Runner
from marimo._runtime.runner.scheduler import SequentialScheduler
from marimo._types.ids import CellId_t
from marimo._utils.code import hash_code
from tests._messaging.mocks import MockStream

if TYPE_CHECKING:
    from marimo._ast.cell import CellImpl
    from marimo._core.protocol import Revision
    from tests.conftest import MockedKernel


def _interrupt(*_args: Any, **_kwargs: Any) -> None:
    construct_interrupt_handler()(signal.SIGINT, None)
    pytest.fail("Expected SIGINT to interrupt the active scheduler")


@pytest.mark.parametrize(
    ("target", "method", "code", "expected"),
    [
        (ExecutionAttempt, "activate", "pass", CancelledOutcome),
        (Runner, "_finalize_run_result", "1 / 0", ExecutionFailure),
        (Runner, "_update_debugger_state", "1 / 0", ExecutionFailure),
        (CellNotificationUtils, "broadcast_error", "1 / 0", ExecutionFailure),
        (
            CellNotificationUtils,
            "broadcast_error",
            "raise KeyboardInterrupt",
            CancelledOutcome,
        ),
    ],
)
async def test_interrupt_preserves_execution_outcome(
    mocked_kernel: MockedKernel,
    target: type,
    method: str,
    code: str,
    expected: type,
) -> None:
    with patch.object(target, method, side_effect=_interrupt) as injected:
        await mocked_kernel.k.run(
            [ExecuteCellCommand(cell_id=CellId_t("a"), code=code)]
        )

    injected.assert_called_once()
    events = mocked_kernel.stream.operations
    (completed,) = [
        op
        for op in events
        if isinstance(op, ExecutionNotification) and op.phase == "completed"
    ]
    assert isinstance(completed.outcome, expected)
    if isinstance(completed.outcome, ExecutionFailure):
        assert isinstance(completed.outcome.error, MarimoExceptionRaisedError)
        assert completed.outcome.error.exception_type == "ZeroDivisionError"
    assert any(isinstance(op, InterruptedNotification) for op in events)


async def test_completion_precedes_deferred_interrupt(
    mocked_kernel: MockedKernel, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt_completion(message: ExecutionNotification) -> None:
        if message.phase == "completed":
            construct_interrupt_handler()(signal.SIGINT, None)
        broadcast_notification(message)

    monkeypatch.setattr(
        "marimo._runtime.execution.broadcast_notification",
        interrupt_completion,
    )
    await mocked_kernel.k.run_scratchpad("pass")
    completed, interrupted = [
        op
        for op in mocked_kernel.stream.operations
        if isinstance(op, InterruptedNotification)
        or (isinstance(op, ExecutionNotification) and op.phase == "completed")
    ]
    assert isinstance(completed, ExecutionNotification)
    assert completed.outcome == SucceededOutcome()
    assert isinstance(interrupted, InterruptedNotification)


def test_finish_keeps_first_outcome(mocked_kernel: MockedKernel) -> None:
    attempt = ExecutionAttempt.plan(CellId_t("a"), "pass")
    attempt.finish(SucceededOutcome())
    attempt.finish(CancelledOutcome())
    assert [
        op.outcome
        for op in mocked_kernel.stream.operations
        if isinstance(op, ExecutionNotification) and op.phase == "completed"
    ] == [SucceededOutcome()]


@pytest.mark.parametrize("interrupt", [False, True])
async def test_completion_hides_exception_in_run_mode(
    run_mode_kernel: MockedKernel,
    interrupt: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if interrupt:
        monkeypatch.setattr(
            "marimo._runtime.runner.hooks_post_execution._cell_error",
            _interrupt,
        )
    await run_mode_kernel.k.run_scratchpad("raise ValueError('private')")
    (completed,) = [
        op
        for op in run_mode_kernel.stream.operations
        if isinstance(op, ExecutionNotification) and op.phase == "completed"
    ]
    assert isinstance(completed.outcome, ExecutionFailure)
    assert "private" not in serialize_kernel_message(completed).decode()
    if interrupt:
        assert isinstance(completed.outcome.error, UnknownError)
        assert any(
            isinstance(op, InterruptedNotification)
            for op in run_mode_kernel.stream.operations
        )
    else:
        (displayed,) = [
            op.output.data
            for op in run_mode_kernel.stream.cell_notifications
            if op.output is not None
            and op.output.channel == CellChannel.MARIMO_ERROR
        ]
        assert isinstance(completed.outcome.error, MarimoInternalError)
        assert displayed == [completed.outcome.error]


@pytest.mark.parametrize("target", ["notebook", "scratch"])
async def test_interrupt_during_sanitization_preserves_compile_failure(
    run_mode_kernel: MockedKernel, target: str
) -> None:
    kernel = run_mode_kernel.k
    code = "private = !!!"
    run = (
        kernel.run_scratchpad(code)
        if target == "scratch"
        else kernel.run(
            [ExecuteCellCommand(cell_id=CellId_t("child"), code=code)]
        )
    )
    with (
        kernel._install_execution_context(CellId_t("outer")),
        patch.object(
            CellNotificationUtils, "sanitize_error", side_effect=_interrupt
        ),
        pytest.raises(KeyboardInterrupt),
    ):
        await run

    (completed,) = [
        op
        for op in run_mode_kernel.stream.operations
        if isinstance(op, ExecutionNotification) and op.phase == "completed"
    ]
    assert isinstance(completed.outcome, ExecutionFailure)
    assert isinstance(completed.outcome.error, UnknownError)
    assert "private" not in serialize_kernel_message(completed).decode()


@pytest.mark.parametrize("code", ["3 * 3", "if !!!"])
async def test_scratch_is_planned_before_compilation(
    mocked_kernel: MockedKernel, code: str
) -> None:
    kernel = mocked_kernel.k
    compile_cell = kernel._try_compiling_cell

    def compile_after_planning(*args: Any, **kwargs: Any) -> Any:
        messages = MockStream(mocked_kernel.stream).operations
        assert [
            (m["op"], m.get("phase"), m.get("code")) for m in messages
        ] == [("execution", "planned", code)]
        return compile_cell(*args, **kwargs)

    with patch.object(
        kernel, "_try_compiling_cell", side_effect=compile_after_planning
    ):
        await KernelRequestHandlers(kernel)._handle_execute_scratchpad(
            ExecuteScratchpadCommand(code=code)
        )


@pytest.mark.parametrize("failed_code", ["if !!!", "1 / 0"])
async def test_a_retry_has_its_own_identity_and_source(
    mocked_kernel: MockedKernel, failed_code: str
) -> None:
    await KernelRequestHandlers(mocked_kernel.k)._handle_execute_scratchpad(
        ExecuteScratchpadCommand(
            run_id="retry",
            notebook_cells=(),
            code=(
                "import marimo._code_mode as cm\n"
                "from marimo._runtime.commands import ExecuteCellCommand, ExecuteCellsCommand\n"
                f"await cm.get_context().execute_command(ExecuteCellsCommand(execution_requests=[ExecuteCellCommand(cell_id='child', code={failed_code!r})]))\n"
                "await cm.get_context().execute_command(ExecuteCellsCommand(execution_requests=[ExecuteCellCommand(cell_id='child', code='x = 42')]))\n"
            ),
        )
    )
    messages = MockStream(mocked_kernel.stream).parsed_operations
    attempts = [
        m
        for m in messages
        if isinstance(m, ExecutionNotification) and m.cell_id == "child"
    ]
    planned = [m for m in attempts if m.phase == "planned"]
    assert len({m.execution_id for m in planned}) == 2
    assert [(m.phase, m.code) for m in attempts] == (
        [("planned", None)]
        + ([] if failed_code == "if !!!" else [("running", None)])
        + [
            ("completed", None),
            ("planned", None),
            ("running", None),
            ("completed", None),
        ]
    )
    assert {m.run_id for m in attempts} == {"retry"}
    first, second = (m for m in attempts if m.phase == "completed")
    assert isinstance(first.outcome, ExecutionFailure)
    assert second.outcome == SucceededOutcome()


@pytest.mark.parametrize("mode", ["edit", "run"])
async def test_execution_source_is_private_in_app_mode(
    mocked_kernel: MockedKernel, mode: str
) -> None:
    with patch("marimo._runtime.execution.get_mode", return_value=mode):
        await KernelRequestHandlers(
            mocked_kernel.k
        )._handle_execute_scratchpad(
            ExecuteScratchpadCommand(
                code="secret = 42", code_fingerprint="custom:secret"
            )
        )
    attempts = [
        m
        for m in MockStream(mocked_kernel.stream).parsed_operations
        if isinstance(m, ExecutionNotification)
    ]
    assert attempts[0].code_fingerprint == "custom:secret"
    assert [m.code for m in attempts] == [
        "secret = 42" if mode == "edit" else None,
        None,
        None,
    ]


@pytest.mark.parametrize(
    ("parent", "reason"),
    [
        ("x = 1 / 0", "upstream-failed"),
        ("import marimo as mo; mo.stop(True); x = 1", "upstream-stopped"),
    ],
)
async def test_skipped_attempt_completes_without_starting(
    mocked_kernel: MockedKernel, parent: str, reason: str
) -> None:
    await KernelRequestHandlers(mocked_kernel.k)._handle_execute_scratchpad(
        ExecuteScratchpadCommand(
            run_id="skipped",
            notebook_cells=(),
            code=(
                "import marimo._code_mode as cm\n"
                "from marimo._runtime.commands import ExecuteCellCommand, ExecuteCellsCommand\n"
                "await cm.get_context().execute_command(ExecuteCellsCommand("
                f"execution_requests=[ExecuteCellCommand(cell_id='parent', code={parent!r}), ExecuteCellCommand(cell_id='child', code='y = x')]))"
            ),
        )
    )
    messages = MockStream(mocked_kernel.stream).operations
    child = [m for m in messages if m.get("cell_id") == "child"]
    assert [m["phase"] for m in child if m["op"] == "execution"] == snapshot(
        ["planned", "completed"]
    )
    planned = next(m for m in child if m.get("phase") == "planned")
    error = next(m for m in child if m.get("output"))
    assert error["execution_id"] == planned["execution_id"]
    assert child[-1]["phase"] == "completed"
    assert child[-1]["outcome"]["kind"] == "skipped"
    assert child[-1]["outcome"]["reason"] == reason
    assert child[-1]["outcome"]["cause"]["raising_cell"] == "parent"
    parent_result = next(
        m["outcome"]["kind"]
        for m in messages
        if m.get("cell_id") == "parent" and m.get("phase") == "completed"
    )
    assert parent_result == (
        "failed" if reason == "upstream-failed" else "succeeded"
    )


@pytest.mark.parametrize(
    "fault", ["interrupt", "nested-completion", "input-lookup"]
)
async def test_skipped_dependents_finish_after_runner_error(
    mocked_kernel: MockedKernel, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    kernel = mocked_kernel.k
    cells = [
        ExecuteCellCommand(cell_id=CellId_t("a"), code="x = 1 / 0"),
        ExecuteCellCommand(cell_id=CellId_t("b"), code="y = x"),
        ExecuteCellCommand(cell_id=CellId_t("c"), code="z = x"),
    ]
    if fault == "interrupt":
        cancel = SequentialScheduler.cancel

        def interrupt_after_cancel(
            scheduler: SequentialScheduler, cell_id: CellId_t
        ) -> None:
            cancel(scheduler, cell_id)
            _interrupt()

        monkeypatch.setattr(
            SequentialScheduler, "cancel", interrupt_after_cancel
        )
        await kernel.run(cells)
        assert any(
            isinstance(op, InterruptedNotification)
            for op in mocked_kernel.stream.operations
        )
    elif fault == "nested-completion":

        def interrupt_first_skip(message: ExecutionNotification) -> None:
            if message.cell_id == "b" and message.phase == "completed":
                construct_interrupt_handler()(signal.SIGINT, None)
            broadcast_notification(message)

        monkeypatch.setattr(
            "marimo._runtime.execution.broadcast_notification",
            interrupt_first_skip,
        )
        with (
            kernel._install_execution_context(CellId_t("outer")),
            pytest.raises(KeyboardInterrupt),
        ):
            await kernel.run(cells)
    else:
        read_inputs = kernel._read_inputs

        def fail_lookup(cell: CellImpl) -> dict[str, Revision | None] | None:
            if cell.cell_id == "b":
                raise RuntimeError("input lookup failed")
            return read_inputs(cell)

        monkeypatch.setattr(kernel, "_read_inputs", fail_lookup)
        with pytest.raises(RuntimeError, match="input lookup failed"):
            await kernel.run(cells)

    dependents = [
        op
        for op in mocked_kernel.stream.operations
        if isinstance(op, ExecutionNotification)
        and op.cell_id != "a"
        and op.phase == "completed"
    ]
    assert sorted(op.cell_id for op in dependents) == ["b", "c"]
    for op in dependents:
        assert isinstance(op.outcome, ExecutionSkipped)
        assert op.outcome.reason == "upstream-failed"
        assert isinstance(op.outcome.cause, MarimoExceptionRaisedError)
        assert op.outcome.cause.raising_cell == "a"


async def test_nested_commands_can_evaluate_an_outer_queued_cell(
    mocked_kernel: MockedKernel,
) -> None:
    inner = (
        "x = 42\n"
        "import marimo._code_mode as cm\n"
        "from marimo._runtime.commands import ExecuteCellCommand, ExecuteCellsCommand\n"
        "await cm.get_context().execute_command(ExecuteCellsCommand("
        "execution_requests=[ExecuteCellCommand(cell_id='b', code='print(x)')]))"
    )
    await KernelRequestHandlers(mocked_kernel.k)._handle_execute_scratchpad(
        ExecuteScratchpadCommand(
            run_id="nested",
            notebook_cells=(),
            code=(
                "import marimo._code_mode as cm\n"
                "from marimo._runtime.commands import ExecuteCellCommand, ExecuteCellsCommand\n"
                "await cm.get_context().execute_command(ExecuteCellsCommand("
                f"execution_requests=[ExecuteCellCommand(cell_id='a', code={inner!r}), ExecuteCellCommand(cell_id='b', code='print(x)')]))"
            ),
        )
    )
    attempts = [
        m
        for m in MockStream(mocked_kernel.stream).parsed_operations
        if isinstance(m, ExecutionNotification) and m.cell_id == "b"
    ]
    assert [m.phase for m in attempts] == snapshot(
        ["planned", "running", "completed", "planned", "running", "completed"]
    )
    assert len({m.execution_id for m in attempts}) == 2
    # The nested command ran the attempt the outer run had planned for `b`.
    assert len({m.execution_id for m in attempts[:3]}) == 1


async def test_a_nested_edit_supersedes_the_outer_queued_attempt(
    mocked_kernel: MockedKernel,
) -> None:
    inner = (
        "x = 42\n"
        "import marimo._code_mode as cm\n"
        "from marimo._runtime.commands import ExecuteCellCommand, ExecuteCellsCommand\n"
        "await cm.get_context().execute_command(ExecuteCellsCommand("
        "execution_requests=[ExecuteCellCommand(cell_id='b', code='print(x + 1)')]))"
    )
    await KernelRequestHandlers(mocked_kernel.k)._handle_execute_scratchpad(
        ExecuteScratchpadCommand(
            run_id="superseded",
            notebook_cells=(),
            code=(
                "import marimo._code_mode as cm\n"
                "from marimo._runtime.commands import ExecuteCellCommand, ExecuteCellsCommand\n"
                "await cm.get_context().execute_command(ExecuteCellsCommand("
                f"execution_requests=[ExecuteCellCommand(cell_id='a', code={inner!r}), ExecuteCellCommand(cell_id='b', code='print(x)')]))"
            ),
        )
    )
    attempts = [
        m
        for m in MockStream(mocked_kernel.stream).parsed_operations
        if isinstance(m, ExecutionNotification) and m.cell_id == "b"
    ]
    # The outer run's attempt for `print(x)` ends unrun once the nested
    # command changes `b`. The nested command and then the outer run each
    # plan an attempt for `print(x + 1)`.
    assert [(m.phase, m.outcome) for m in attempts] == [
        ("planned", None),
        ("completed", ExecutionSkipped("superseded")),
        ("planned", None),
        ("running", None),
        ("completed", SucceededOutcome()),
        ("planned", None),
        ("running", None),
        ("completed", SucceededOutcome()),
    ]
    assert len({m.execution_id for m in attempts}) == 3
    assert attempts[0].code_hash == hash_code("print(x)")
    assert (
        attempts[2].code_hash
        == attempts[5].code_hash
        == hash_code("print(x + 1)")
    )


async def test_a_reactive_run_plans_every_cell_before_the_first_starts(
    mocked_kernel: MockedKernel,
) -> None:
    kernel = mocked_kernel.k
    await kernel.run(
        [
            ExecuteCellCommand(cell_id=CellId_t("a"), code="x = 1"),
            ExecuteCellCommand(cell_id=CellId_t("b"), code="y = x"),
        ]
    )
    await KernelRequestHandlers(kernel)._handle_execute_multiple(
        ExecuteCellsCommand(
            execution_requests=[
                ExecuteCellCommand(cell_id=CellId_t("a"), code="x = 2")
            ],
            run_id="second",
        )
    )
    lifecycle = [
        (m.cell_id, m.phase)
        for m in MockStream(mocked_kernel.stream).parsed_operations
        if isinstance(m, ExecutionNotification) and m.run_id == "second"
    ]
    assert lifecycle == [
        ("a", "planned"),
        ("b", "planned"),
        ("a", "running"),
        ("a", "completed"),
        ("b", "running"),
        ("b", "completed"),
    ]


@pytest.mark.parametrize("second", ["y = 1 / 0", "raise KeyboardInterrupt"])
async def test_skipped_attempt_can_report_multiple_errors(
    mocked_kernel: MockedKernel, second: str
) -> None:
    await KernelRequestHandlers(mocked_kernel.k)._handle_execute_multiple(
        ExecuteCellsCommand(
            execution_requests=[
                ExecuteCellCommand(
                    cell_id="a", code="x = 1 / 0", code_fingerprint="custom:a"
                ),
                ExecuteCellCommand(
                    cell_id="b", code=second, code_fingerprint="custom:b"
                ),
                ExecuteCellCommand(
                    cell_id="c", code="z = x + y", code_fingerprint="custom:c"
                ),
            ]
        )
    )
    messages = [
        m
        for m in MockStream(mocked_kernel.stream).operations
        if m.get("cell_id") == "c"
    ]
    assert [
        m["phase"] for m in messages if m["op"] == "execution"
    ] == snapshot(["planned", "completed"])
    errors = [m for m in messages if m.get("output")]
    assert len(errors) == 2
    (outcome,) = [
        m["outcome"] for m in messages if m.get("phase") == "completed"
    ]
    assert outcome["reason"] == "upstream-failed"
    assert outcome["cause"]["raising_cell"] == "a"
    planned = next(m for m in messages if m.get("phase") == "planned")
    assert {m["execution_id"] for m in errors} == {planned["execution_id"]}
    assert planned["code_fingerprint"] == "custom:c"


@pytest.mark.parametrize(
    "code", ["x = 1", "x\u00a0= 1", "if !!!", "x = 1 / 0"]
)
@pytest.mark.parametrize("mode", ["edit", "run"])
async def test_submitted_fingerprint_survives_execution(
    mocked_kernel: MockedKernel, code: str, mode: str
) -> None:
    with patch("marimo._runtime.execution.get_mode", return_value=mode):
        await KernelRequestHandlers(mocked_kernel.k)._handle_execute_multiple(
            ExecuteCellsCommand(
                execution_requests=[
                    ExecuteCellCommand(
                        cell_id=CellId_t("a"),
                        code=code,
                        code_fingerprint="custom:v1:a",
                    )
                ]
            )
        )
    planned = [
        (m.cell_id, m.code, m.code_hash, m.code_fingerprint)
        for m in MockStream(mocked_kernel.stream).parsed_operations
        if isinstance(m, ExecutionNotification) and m.phase == "planned"
    ]
    assert planned == [("a", None, hash_code(code), "custom:v1:a")]


async def test_reactive_runs_retain_fingerprints_and_edits_replace_them(
    mocked_kernel: MockedKernel,
) -> None:
    handlers = KernelRequestHandlers(mocked_kernel.k)
    await handlers._handle_execute_multiple(
        ExecuteCellsCommand(
            execution_requests=[
                ExecuteCellCommand(
                    cell_id=CellId_t("a"),
                    code="x = 1",
                    code_fingerprint="custom:a1",
                ),
                ExecuteCellCommand(
                    cell_id=CellId_t("b"),
                    code="y = x + 1",
                    code_fingerprint="custom:b1",
                ),
            ]
        )
    )
    await handlers._handle_execute_multiple(
        ExecuteCellsCommand(
            execution_requests=[
                ExecuteCellCommand(
                    cell_id=CellId_t("a"),
                    code="x = 2",
                    code_fingerprint="custom:a2",
                )
            ]
        )
    )
    # A new submission can change identity without changing the source.
    await handlers._handle_execute_multiple(
        ExecuteCellsCommand(
            execution_requests=[
                ExecuteCellCommand(
                    cell_id=CellId_t("b"),
                    code="y = x + 1",
                    code_fingerprint="custom:b2",
                )
            ]
        )
    )
    planned = [
        (m.cell_id, m.code_fingerprint)
        for m in MockStream(mocked_kernel.stream).parsed_operations
        if isinstance(m, ExecutionNotification) and m.phase == "planned"
    ]
    assert planned == [
        ("a", "custom:a1"),
        ("b", "custom:b1"),
        ("a", "custom:a2"),
        ("b", "custom:b1"),
        ("b", "custom:b2"),
    ]


async def test_pending_ancestor_retains_submitted_fingerprint(
    mocked_kernel: MockedKernel,
) -> None:
    kernel = mocked_kernel.k
    kernel._pending_execution_requests[CellId_t("a")] = ExecuteCellCommand(
        cell_id=CellId_t("a"), code="x = 1", code_fingerprint="custom:a"
    )
    await kernel.run(
        [
            ExecuteCellCommand(
                cell_id=CellId_t("b"),
                code="y = x",
                code_fingerprint="custom:b",
            )
        ]
    )
    planned = [
        (m.cell_id, m.code_fingerprint)
        for m in MockStream(mocked_kernel.stream).parsed_operations
        if isinstance(m, ExecutionNotification) and m.phase == "planned"
    ]
    assert planned == [("a", "custom:a"), ("b", "custom:b")]


@pytest.mark.parametrize("size", [4, 500])
def test_planning_payload_is_independent_of_notebook_source_size(
    size: int,
) -> None:
    def planned_bytes(code: str) -> int:
        with patch(
            "marimo._runtime.execution.broadcast_notification"
        ) as notify:
            for i in range(size):
                ExecutionAttempt.plan(CellId_t(str(i)), code)
        assert notify.call_count == size
        return sum(
            len(serialize_kernel_message(message))
            for (message,), _ in notify.call_args_list
        )

    assert planned_bytes("x = 1") == planned_bytes("#" + "x" * 4096)
