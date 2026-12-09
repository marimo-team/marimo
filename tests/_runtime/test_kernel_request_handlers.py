# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from marimo._core import protocol
from marimo._messaging.notification import (
    FunctionCallResultNotification,
    HumanReadableStatus,
    ModelOutcomeNotification,
    ModelReplyNotification,
    UIElementMessageNotification,
)
from marimo._runtime.commands import (
    ExecuteCellCommand,
    ExecuteCellsCommand,
    ExecuteScratchpadCommand,
    InstallPackagesCommand,
    InvokeFunctionCommand,
    InvokeModelFunctionCommand,
    ModelCommand,
    ModelUpdateMessage,
    UpdateAgentAttachmentsCommand,
    UpdateModelCommand,
)
from marimo._runtime.kernel_request_handlers import KernelRequestHandlers
from marimo._types.ids import CellId_t, RequestId, WidgetModelId
from tests._messaging.mocks import MockStream

if TYPE_CHECKING:
    from marimo._runtime.runtime import Kernel
    from tests.conftest import MockedKernel


async def test_agent_callback_marks_state_reader_stale_in_lazy_mode(
    lazy_kernel: Kernel,
) -> None:
    reader = ExecuteCellCommand(
        cell_id=CellId_t("reader"), code="displayed = agents()"
    )
    await lazy_kernel.run(
        [
            ExecuteCellCommand(
                cell_id=CellId_t("state"),
                code="import marimo as mo\nagents, set_agents = mo.state(None)",
            ),
            reader,
        ]
    )
    lazy_kernel.agent_connections.subscribe(lazy_kernel.globals["set_agents"])
    assert not lazy_kernel.graph.cells[reader.cell_id].stale

    await lazy_kernel.router.dispatch(
        UpdateAgentAttachmentsCommand(attachments=())
    )

    assert lazy_kernel.globals["agents"]() == ()
    assert lazy_kernel.graph.cells[reader.cell_id].stale
    assert lazy_kernel.globals["displayed"] is None


async def test_nested_commands_complete_the_run_once(
    mocked_kernel: MockedKernel,
) -> None:
    await KernelRequestHandlers(mocked_kernel.k)._handle_execute_scratchpad(
        ExecuteScratchpadCommand(
            run_id="outer",
            notebook_cells=(),
            code=(
                "import marimo._code_mode as cm\n"
                "from marimo._runtime.commands import ExecuteCellCommand, ExecuteCellsCommand\n"
                "await cm.get_context().execute_command(ExecuteCellsCommand("
                "execution_requests=[ExecuteCellCommand(cell_id='child', code='x = 42')]))"
            ),
        )
    )
    messages = MockStream(mocked_kernel.stream).operations
    assert [m["run_id"] for m in messages if m["op"] == "completed-run"] == [
        "outer"
    ]
    assert {m["run_id"] for m in messages if m["op"] == "cell-op"} == {"outer"}
    assert messages[-1]["op"] == "completed-run"


async def test_cell_runs_carry_the_requested_run_id(
    mocked_kernel: MockedKernel,
) -> None:
    await KernelRequestHandlers(mocked_kernel.k)._handle_execute_multiple(
        ExecuteCellsCommand(
            execution_requests=[
                ExecuteCellCommand(cell_id=CellId_t("a"), code="x = 1")
            ],
            run_id="run-1",
        )
    )
    messages = MockStream(mocked_kernel.stream).operations
    assert [m["run_id"] for m in messages if m["op"] == "completed-run"] == [
        "run-1"
    ]
    assert {m["run_id"] for m in messages if m["op"] == "cell-op"} == {"run-1"}


async def test_package_install_rerun_completes_its_run(
    mocked_kernel: MockedKernel,
) -> None:
    kernel = mocked_kernel.k
    cell_id = CellId_t("a")
    kernel._maybe_register_cell(cell_id, "import math", stale=False)

    async def install(request: InstallPackagesCommand) -> None:
        del request
        await kernel.maybe_autorun_cells({cell_id})

    with patch.object(
        kernel.packages_callbacks,
        "install_missing_packages",
        side_effect=install,
    ):
        await kernel.router.dispatch(
            InstallPackagesCommand(manager="pip", versions={"math": ""})
        )

    messages = MockStream(mocked_kernel.stream).operations
    planned = [
        m
        for m in messages
        if m["op"] == "execution" and m["phase"] == "planned"
    ]
    completed = [m for m in messages if m["op"] == "completed-run"]
    assert len(planned) == len(completed) == 1
    assert planned[0]["run_id"] is not None
    assert completed[0]["run_id"] == planned[0]["run_id"]
    assert messages[-1]["op"] == "completed-run"


async def test_a_failed_command_flushes_before_completing(
    mocked_kernel: MockedKernel,
) -> None:
    stream = MockStream(mocked_kernel.stream)
    flushed = []

    def flush() -> None:
        flushed.append(list(stream.operations))

    with (
        patch.object(
            mocked_kernel.k, "run", side_effect=RuntimeError("failed")
        ),
        patch.object(mocked_kernel.stream, "flush_console", side_effect=flush),
        pytest.raises(RuntimeError, match="failed"),
    ):
        await KernelRequestHandlers(mocked_kernel.k)._handle_execute_multiple(
            ExecuteCellsCommand(execution_requests=[])
        )
    assert flushed == [[]]
    assert [
        (m["op"], m["outcome"], m["error"]) for m in stream.operations
    ] == [("completed-run", "failed", "failed")]


async def test_independent_task_does_not_own_the_enclosing_cycle(
    mocked_kernel: MockedKernel,
) -> None:
    handlers = KernelRequestHandlers(mocked_kernel.k)
    await handlers._handle_execute_scratchpad(
        ExecuteScratchpadCommand(
            run_id="outer",
            notebook_cells=(),
            code=(
                "import asyncio\n"
                "import marimo._code_mode as cm\n"
                "from marimo._runtime.commands import ExecuteScratchpadCommand\n"
                "await asyncio.gather(cm.get_context().execute_command(\n"
                "    ExecuteScratchpadCommand(code='3 * 3', request=None)))\n"
                "42"
            ),
        )
    )
    messages = MockStream(mocked_kernel.stream).operations
    completed = [m for m in messages if m["op"] == "completed-run"]
    assert len(completed) == 2
    assert completed[0]["run_id"] != "outer"
    assert completed[1]["run_id"] == "outer"
    running = [
        m["run_id"]
        for m in messages
        if m["op"] == "cell-op" and m["status"] == "running"
    ]
    assert running == ["outer", completed[0]["run_id"]]


class TestReceiveModelMessage:
    @pytest.fixture
    def model_command(self) -> ModelCommand:
        return ModelCommand(
            model_id=WidgetModelId("comm-id"),
            message=ModelUpdateMessage(state={}, buffer_paths=[]),
            buffers=[],
        )

    async def test_empty_state_skips_ui_dispatch(
        self,
        mocked_kernel: MockedKernel,
        model_command: ModelCommand,
    ) -> None:
        kernel = mocked_kernel.k
        handlers = KernelRequestHandlers(kernel)

        with (
            patch(
                "marimo._runtime.kernel_request_handlers.WIDGET_COMM_MANAGER"
            ) as mock_comm_manager,
            patch.object(
                kernel,
                "set_ui_element_value",
                new=AsyncMock(),
            ) as mock_set_ui,
        ):
            mock_comm_manager.receive_comm_message.return_value = (
                "ui-element-id",
                {},
            )
            kernel.state_updates = MagicMock()
            kernel.state_updates.__bool__ = MagicMock(return_value=False)

            await handlers._handle_receive_model_message(model_command)

            mock_set_ui.assert_not_called()

    async def test_non_empty_state_dispatches(
        self,
        mocked_kernel: MockedKernel,
        model_command: ModelCommand,
    ) -> None:
        kernel = mocked_kernel.k
        handlers = KernelRequestHandlers(kernel)

        with (
            patch(
                "marimo._runtime.kernel_request_handlers.WIDGET_COMM_MANAGER"
            ) as mock_comm_manager,
            patch.object(
                kernel,
                "set_ui_element_value",
                new=AsyncMock(return_value=True),
            ) as mock_set_ui,
        ):
            mock_comm_manager.receive_comm_message.return_value = (
                "ui-element-id",
                {"value": 1},
            )

            await handlers._handle_receive_model_message(model_command)

            mock_set_ui.assert_awaited_once()


async def test_host_model_write_only_emits_model_outcome(
    mocked_kernel: MockedKernel,
) -> None:
    kernel = mocked_kernel.k
    await kernel.router.dispatch(
        ExecuteCellsCommand(
            execution_requests=[
                ExecuteCellCommand(
                    cell_id=CellId_t("slider"),
                    code="import marimo as mo\ns = mo.ui.slider(0, 10)",
                )
            ]
        )
    )
    await kernel.router.dispatch(
        UpdateModelCommand(
            model_id=kernel.globals["s"]._id,
            state={"value": 4},
            request_id="write",
        )
    )
    messages = MockStream(mocked_kernel.stream).parsed_operations
    [outcome] = [
        m for m in messages if isinstance(m, ModelOutcomeNotification)
    ]
    assert outcome.update.state == {"value": 4}
    assert not any(
        isinstance(m, UIElementMessageNotification) for m in messages
    )


async def test_host_password_model_keeps_the_real_value(
    mocked_kernel: MockedKernel,
) -> None:
    kernel = mocked_kernel.k
    await kernel.run(
        [
            ExecuteCellCommand(
                cell_id=CellId_t("password"),
                code="import marimo as mo\npassword = mo.ui.text('demo-initial', kind='password')",
            )
        ]
    )
    widget = kernel.globals["password"]
    assert widget._value_frontend == "demo-initial"
    assert "demo-initial" not in widget.text
    assert widget._model_enabled
    for index, value in enumerate(["", "demo-edit"]):
        await kernel.router.dispatch(
            UpdateModelCommand(
                model_id=widget._id,
                state={"value": value},
                request_id=str(index),
            )
        )
        assert widget.value == value
    await kernel.router.dispatch(
        UpdateModelCommand(
            model_id=widget._id, state={"value": 42}, request_id="invalid"
        )
    )
    assert widget.value == "demo-edit"
    outcomes = [
        (m.update.outcome, m.update.state)
        for m in MockStream(mocked_kernel.stream).parsed_operations
        if isinstance(m, ModelOutcomeNotification)
    ]
    assert outcomes == [
        ("applied", {"value": ""}),
        ("applied", {"value": "demo-edit"}),
        ("failed", {"value": "demo-edit"}),
    ]


async def test_model_function_uses_legacy_argument_parsing(
    mocked_kernel: MockedKernel,
) -> None:
    pytest.importorskip("pandas")
    kernel = mocked_kernel.k
    await kernel.router.dispatch(
        ExecuteCellsCommand(
            execution_requests=[
                ExecuteCellCommand(
                    cell_id=CellId_t("table"),
                    code=(
                        "import marimo as mo\n"
                        "import pandas as pd\n"
                        "table = mo.ui.table(pd.DataFrame({'value': [1]}), "
                        "selection='single')"
                    ),
                )
            ]
        )
    )
    model_id = kernel.globals["table"]._id
    for command in (InvokeFunctionCommand, InvokeModelFunctionCommand):
        await kernel.router.dispatch(
            command(
                function_call_id=RequestId("call-id"),
                namespace=model_id,
                function_name="get_size_bytes",
                args={"_metadata": True},
            )
        )

    messages = MockStream(mocked_kernel.stream).parsed_operations
    [legacy] = [
        msg
        for msg in messages
        if isinstance(msg, FunctionCallResultNotification)
    ]
    [model] = [
        msg for msg in messages if isinstance(msg, ModelReplyNotification)
    ]
    assert legacy.status.code == "ok"
    assert model.message.payload == {
        "contract": "marimo.rpc.v1",
        "type": "result",
        "value": legacy.return_value,
    }


async def test_model_function_reports_failure_details(
    mocked_kernel: MockedKernel,
) -> None:
    kernel = mocked_kernel.k
    request = InvokeModelFunctionCommand(
        function_call_id=RequestId("call-id"),
        namespace="model-id",
        function_name="search",
        args={},
    )
    status = HumanReadableStatus(code="error", message="Table is unavailable")
    with patch.object(
        kernel,
        "function_call_request",
        new=AsyncMock(return_value=(status, None, True)),
    ):
        await kernel.router.dispatch(request)

    [reply] = [
        message
        for message in MockStream(mocked_kernel.stream).parsed_operations
        if isinstance(message, ModelReplyNotification)
    ]
    assert reply.message.payload == {
        "contract": "marimo.rpc.v1",
        "type": "error",
        "code": "failed",
        "message": status.message,
    }


async def test_model_function_reports_encoding_failure(
    mocked_kernel: MockedKernel,
) -> None:
    kernel = mocked_kernel.k
    request = InvokeModelFunctionCommand(
        function_call_id=RequestId("call-id"),
        namespace="model-id",
        function_name="get_result",
        args={},
    )
    with patch.object(
        kernel,
        "function_call_request",
        new=AsyncMock(
            return_value=(
                HumanReadableStatus(code="ok"),
                {("a", "b"): 1},
                True,
            )
        ),
    ):
        await kernel.router.dispatch(request)

    assert [
        message
        for message in MockStream(mocked_kernel.stream).parsed_operations
        if isinstance(message, ModelReplyNotification)
    ] == [
        ModelReplyNotification(
            message=protocol.ModelPayload(
                id=protocol.ModelId("model-id"),
                payload={
                    "contract": "marimo.rpc.v1",
                    "type": "error",
                    "code": "failed",
                    "message": "Could not encode the model function result",
                },
            ),
            request_id="call-id",
        )
    ]


@pytest.mark.parametrize(
    "read",
    [
        "input('prompt')",
        "__import__('builtins').input()",
        "__import__('getpass').getpass()",
    ],
)
async def test_noninteractive_scratch_input_is_scoped_to_the_command(
    mocked_kernel: MockedKernel, read: str
) -> None:
    kernel = mocked_kernel.k
    handlers = KernelRequestHandlers(kernel)
    kernel.globals["observed"] = []
    await handlers._handle_execute_scratchpad(
        ExecuteScratchpadCommand(
            code=f"try:\n    {read}\nexcept EOFError:\n    observed.append('EOF')",
            allow_stdin=False,
        )
    )
    await handlers._handle_execute_scratchpad(
        ExecuteScratchpadCommand(code="observed.append(input('interactive'))")
    )
    assert kernel.globals["observed"] == ["EOF", "interactive"]


@pytest.mark.parametrize(
    "read",
    [
        "input('prompt')",
        "__import__('builtins').input()",
        "__import__('getpass').getpass()",
    ],
)
async def test_noninteractive_cell_input_is_scoped_to_the_command(
    mocked_kernel: MockedKernel, read: str
) -> None:
    kernel = mocked_kernel.k
    handlers = KernelRequestHandlers(kernel)
    kernel.globals["observed"] = []
    await handlers._handle_execute_multiple(
        ExecuteCellsCommand(
            execution_requests=[
                ExecuteCellCommand(
                    cell_id=CellId_t("a"),
                    code=f"try:\n    {read}\nexcept EOFError:\n    observed.append('EOF')",
                )
            ],
            allow_stdin=False,
        )
    )
    await handlers._handle_execute_multiple(
        ExecuteCellsCommand(
            execution_requests=[
                ExecuteCellCommand(
                    cell_id=CellId_t("a"),
                    code="observed.append(input('interactive'))",
                )
            ]
        )
    )
    assert kernel.globals["observed"] == ["EOF", "interactive"]
