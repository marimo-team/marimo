# Copyright 2026 Marimo. All rights reserved.
"""A cancelled run ends as interrupted without executing."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from marimo._messaging.notification import (
    CompletedRunNotification,
    ExecutionNotification,
)
from marimo._runtime.commands import (
    CancelRunCommand,
    ExecuteCellCommand,
    ExecuteCellsCommand,
)
from marimo._runtime.kernel_request_handlers import KernelRequestHandlers
from marimo._runtime.runner.scheduler import (
    AsyncScheduler,
    SequentialScheduler,
)
from marimo._types.ids import CellId_t

if TYPE_CHECKING:
    from marimo._runtime.runner.scheduler import Scheduler
    from tests.conftest import MockedKernel


def completed_runs(mocked_kernel: MockedKernel) -> list[tuple[str, str]]:
    return [
        (m.run_id, m.outcome)
        for m in mocked_kernel.stream.parsed_operations
        if isinstance(m, CompletedRunNotification) and m.run_id is not None
    ]


async def test_a_cancelled_run_completes_interrupted_without_executing(
    mocked_kernel: MockedKernel,
) -> None:
    k = mocked_kernel.k

    await k.handle_message(CancelRunCommand(run_id="r1"))

    assert completed_runs(mocked_kernel) == [("r1", "interrupted")]
    assert not any(
        isinstance(m, ExecutionNotification)
        for m in mocked_kernel.stream.parsed_operations
    )


async def test_a_cancellation_issued_inside_another_cycle_leaves_it_alone(
    mocked_kernel: MockedKernel,
) -> None:
    handlers = KernelRequestHandlers(mocked_kernel.k)

    with handlers._run_context("outer"):
        await handlers._handle_cancel_run(CancelRunCommand(run_id="other"))

    assert completed_runs(mocked_kernel) == [("outer", "succeeded")]


async def test_a_later_run_is_unaffected_by_an_earlier_cancellation(
    mocked_kernel: MockedKernel,
) -> None:
    k = mocked_kernel.k

    await k.handle_message(CancelRunCommand(run_id="r1"))
    await k.handle_message(
        ExecuteCellsCommand(
            execution_requests=[
                ExecuteCellCommand(cell_id=CellId_t("c"), code="x = 1")
            ],
            run_id="r2",
        )
    )

    assert k.globals["x"] == 1
    assert completed_runs(mocked_kernel) == [
        ("r1", "interrupted"),
        ("r2", "succeeded"),
    ]


@pytest.mark.parametrize("policy", [SequentialScheduler, AsyncScheduler])
async def test_interrupt_during_execution_ends_only_that_command(
    mocked_kernel: MockedKernel, policy: type[Scheduler]
) -> None:
    kernel = mocked_kernel.k
    kernel._scheduler = policy()
    await kernel.handle_message(
        ExecuteCellsCommand(
            run_id="interrupted",
            execution_requests=[
                ExecuteCellCommand(
                    cell_id=CellId_t("a"),
                    code="x = 1\nraise KeyboardInterrupt",
                ),
                ExecuteCellCommand(cell_id=CellId_t("b"), code="y = x"),
            ],
        )
    )
    assert "y" not in kernel.globals
    await kernel.handle_message(
        ExecuteCellsCommand(
            run_id="next",
            execution_requests=[
                ExecuteCellCommand(cell_id=CellId_t("c"), code="z = 42")
            ],
        )
    )
    assert kernel.globals["z"] == 42
    assert completed_runs(mocked_kernel) == [
        ("interrupted", "interrupted"),
        ("next", "succeeded"),
    ]
