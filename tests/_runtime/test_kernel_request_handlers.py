# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from marimo._runtime.commands import (
    DeleteCellCommand,
    ExecuteCellCommand,
    ExecuteCellsCommand,
    ExecuteScratchpadCommand,
    HTTPRequest,
    InstallPackagesCommand,
    ModelCommand,
    ModelUpdateMessage,
    UpdateAgentAttachmentsCommand,
    UpdateQueryParamsCommand,
    UpdateUIElementCommand,
)
from marimo._runtime.kernel_request_handlers import KernelRequestHandlers
from marimo._types.ids import CellId_t, WidgetModelId
from tests._messaging.mocks import MockStream
from tests._runtime.test_requests import MockHTTPConnection

if TYPE_CHECKING:
    from marimo._runtime.runtime import Kernel
    from tests.conftest import ExecReqProvider, MockedKernel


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
    kernel._maybe_register_cell("a", "import math", stale=False)

    async def install(request: InstallPackagesCommand) -> None:
        del request
        await kernel.maybe_autorun_cells({CellId_t("a")})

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


async def test_navigation_updates_tabs_through_helpers(
    mocked_kernel: MockedKernel, exec_req: ExecReqProvider
) -> None:
    kernel = mocked_kernel.k
    await kernel.run(
        [
            exec_req.get("""
                import marimo as mo
                query_params = mo.query_params()

                def get_tab():
                    return query_params.get("tab", "First")

                def set_tab(value):
                    query_params.set("tab", value)
            """),
            exec_req.get("""
                tabs = mo.ui.tabs(
                    {"First": "a", "Second": "b"},
                    value=get_tab(),
                    on_change=set_tab,
                )
            """),
            exec_req.get(
                "selected = tabs.value\nrequest = mo.app_meta().request"
            ),
        ]
    )
    assert kernel.globals["selected"] == "First"
    request = HTTPRequest.from_request(MockHTTPConnection())
    for tab in ("Second", "First", "Second"):
        mocked_kernel.stream.messages.clear()
        await kernel.router.dispatch(
            UpdateQueryParamsCommand(
                query_params={"tab": tab} if tab == "Second" else {},
                request=request,
            )
        )
        assert (
            kernel.globals["tabs"].value == kernel.globals["selected"] == tab
        )
        assert kernel.globals["request"] == request
        ops = [
            message["op"] for message in mocked_kernel.stream.raw_operations
        ]
        assert ops.count("completed-run") == 1
        assert not any(op.startswith("query-params-") for op in ops)


@pytest.mark.parametrize(
    "code",
    [
        'qp = mo.query_params()\nvalue = qp["tab"]',
        '_qp = mo.query_params()\nvalue = _qp["tab"]',
        'value = mo.query_params().to_dict().get("tab")',
    ],
)
async def test_navigation_tracks_cell_reads(
    k: Kernel, exec_req: ExecReqProvider, code: str
) -> None:
    reader = exec_req.get(code + "\nmarker = object()")
    await k.run([exec_req.get("import marimo as mo"), reader])
    update = UpdateQueryParamsCommand(query_params={"tab": "next"})
    await k.update_query_params(update)
    assert k.globals["value"] == "next"
    marker = k.globals["marker"]
    await k.update_query_params(update)
    assert k.globals["marker"] is marker

    await k.run([exec_req.get_with_id(reader.cell_id, "marker = object()")])
    marker = k.globals["marker"]
    await k.update_query_params(UpdateQueryParamsCommand(query_params={}))
    assert k.globals["marker"] is marker


async def test_navigation_preserves_other_readers_on_delete(
    k: Kernel, exec_req: ExecReqProvider
) -> None:
    deleted = exec_req.get("mo.query_params()")
    await k.run(
        [
            exec_req.get("import marimo as mo"),
            exec_req.get("qp = mo.query_params()"),
            exec_req.get('value = qp["tab"]'),
            exec_req.get('other = mo.query_params()["tab"]'),
            deleted,
        ]
    )
    await k.delete_cell(DeleteCellCommand(cell_id=deleted.cell_id))
    assert deleted.cell_id not in k._query_params_cells
    await k.update_query_params(
        UpdateQueryParamsCommand(query_params={"tab": "next"})
    )
    assert k.globals["value"] == k.globals["other"] == "next"


async def test_navigation_ignores_reads_in_callbacks(
    k: Kernel, exec_req: ExecReqProvider
) -> None:
    await k.run(
        [
            exec_req.get("""
        import marimo as mo
        slider = mo.ui.slider(
            0, 10, on_change=lambda value: mo.query_params().set("n", str(value))
        )
    """)
        ]
    )
    slider = k.globals["slider"]
    await k.router.dispatch(
        UpdateUIElementCommand.from_ids_and_values([(slider._id, 5)])
    )
    assert k.query_params["n"] == "5"
    await k.update_query_params(UpdateQueryParamsCommand(query_params={}))
    assert k.globals["slider"] is slider


async def test_navigation_in_lazy_mode(
    lazy_kernel: Kernel, exec_req: ExecReqProvider
) -> None:
    reader = exec_req.get(
        'import marimo as mo\nvalue = mo.query_params()["tab"]'
    )
    child = exec_req.get("displayed = value")
    await lazy_kernel.run([reader, child])
    await lazy_kernel.router.dispatch(
        UpdateQueryParamsCommand(query_params={"tab": "next"})
    )
    assert lazy_kernel.query_params["tab"] == "next"
    assert lazy_kernel.graph.cells[reader.cell_id].stale
    assert lazy_kernel.graph.cells[child.cell_id].stale
    assert lazy_kernel.globals["value"] is None
    assert lazy_kernel.globals["displayed"] is None
