# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import types
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import marimo as mo
from marimo._dependencies.dependencies import DependencyManager
from marimo._runtime.commands import (
    ExecuteCellCommand,
    ExecuteCellsCommand,
    ExecuteScratchpadCommand,
    InstallPackagesCommand,
    ModelCommand,
    ModelCustomMessage,
    ModelUpdateMessage,
    UpdateAgentAttachmentsCommand,
)
from marimo._runtime.kernel_request_handlers import KernelRequestHandlers
from marimo._types.ids import CellId_t, WidgetModelId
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


HAS_ANYWIDGET = (
    DependencyManager.anywidget.has() and DependencyManager.traitlets.has()
)


def _make_click_widget_app(*, wrap_ui: bool = True) -> mo.App:
    app = mo.App()

    @app.cell
    def _():
        import anywidget
        import traitlets

        import marimo as mo

        return anywidget, mo, traitlets

    @app.cell
    def _(mo):
        get_count, set_count = mo.state(0)
        return get_count, set_count

    @app.cell
    def _(anywidget, set_count, traitlets):
        class ClickWidget(anywidget.AnyWidget):
            _esm = "export default { render() {} };"
            value = traitlets.Int(0).tag(sync=True)

            def __init__(self) -> None:
                super().__init__()
                self.on_msg(self._on_msg)
                self.observe(self._on_value, names=["value"])

            def _on_msg(self, _w, msg, _b):
                if isinstance(msg, dict) and msg.get("event") == "click":
                    set_count(lambda n: n + 1)

            def _on_value(self, change):
                set_count(change["new"])

        return (ClickWidget,)

    if wrap_ui:

        @app.cell
        def _(ClickWidget, mo):
            widget = mo.ui.anywidget(ClickWidget())
            return (widget,)
    else:

        @app.cell
        def _(ClickWidget):
            widget = ClickWidget()
            return (widget,)

    @app.cell
    def _(get_count):
        label = f"Count = {get_count()}"
        return (label,)

    return app


@pytest.mark.skipif(
    not HAS_ANYWIDGET, reason="anywidget and traitlets required"
)
class TestEmbeddedAnywidgetState:
    async def test_embedded_wrapped_anywidget_custom_msg_updates_state(
        self, mocked_kernel: MockedKernel
    ) -> None:
        k = mocked_kernel.k
        k.globals["child_app"] = _make_click_widget_app(wrap_ui=True)
        parent_runs: list[int] = []
        k.globals["parent_runs"] = parent_runs

        await k.run(
            [
                ExecuteCellCommand(
                    cell_id=CellId_t("0"),
                    code="embedding = await child_app.embed()",
                ),
                ExecuteCellCommand(
                    cell_id=CellId_t("1"),
                    code="parent_runs.append(1)\nlabel = embedding.defs['label']",
                ),
            ]
        )

        assert k.globals["label"] == "Count = 0"
        assert len(parent_runs) == 1
        model_id = WidgetModelId(
            k.globals["embedding"].defs["widget"].widget.comm.comm_id
        )

        for expected in (1, 2):
            await k.router.dispatch(
                ModelCommand(
                    model_id=model_id,
                    message=ModelCustomMessage(content={"event": "click"}),
                    buffers=[],
                )
            )
            assert k.globals["embedding"].defs["get_count"]() == expected
            assert (
                k.globals["embedding"].defs["label"] == f"Count = {expected}"
            )
            assert k.globals["label"] == f"Count = {expected}"

        assert len(parent_runs) == 3

        # No-op custom message and unknown model_id should not re-run parent.
        await k.router.dispatch(
            ModelCommand(
                model_id=model_id,
                message=ModelCustomMessage(content={"event": "noop"}),
                buffers=[],
            )
        )
        await k.router.dispatch(
            ModelCommand(
                model_id=WidgetModelId("nonexistent-comm"),
                message=ModelCustomMessage(content={"event": "click"}),
                buffers=[],
            )
        )
        assert len(parent_runs) == 3
        assert k.globals["label"] == "Count = 2"

    async def test_embedded_unwrapped_anywidget_custom_and_update_msg(
        self, mocked_kernel: MockedKernel
    ) -> None:
        k = mocked_kernel.k
        k.globals["child_app"] = _make_click_widget_app(wrap_ui=False)

        await k.run(
            [
                ExecuteCellCommand(
                    cell_id=CellId_t("0"),
                    code="embedding = await child_app.embed()",
                ),
                ExecuteCellCommand(
                    cell_id=CellId_t("1"),
                    code="label = embedding.defs['label']",
                ),
            ]
        )

        assert k.globals["label"] == "Count = 0"
        model_id = WidgetModelId(
            k.globals["embedding"].defs["widget"].comm.comm_id
        )

        await k.router.dispatch(
            ModelCommand(
                model_id=model_id,
                message=ModelCustomMessage(content={"event": "click"}),
                buffers=[],
            )
        )
        assert k.globals["embedding"].defs["label"] == "Count = 1"
        assert k.globals["label"] == "Count = 1"

        await k.router.dispatch(
            ModelCommand(
                model_id=model_id,
                message=ModelUpdateMessage(
                    state={"value": 7}, buffer_paths=[]
                ),
                buffers=[],
            )
        )
        assert k.globals["embedding"].defs["label"] == "Count = 7"
        assert k.globals["label"] == "Count = 7"

    async def test_nested_embedded_anywidget_updates_all_ancestors(
        self, mocked_kernel: MockedKernel
    ) -> None:
        leaf_app = _make_click_widget_app(wrap_ui=True)

        middle_app = mo.App()

        @middle_app.cell
        def _():
            leaf_app = None
            return (leaf_app,)

        @middle_app.cell
        async def _(leaf_app):
            leaf_embed = await leaf_app.embed()
            return (leaf_embed,)

        @middle_app.cell
        def _(leaf_embed):
            middle_label = f"Middle({leaf_embed.defs['label']})"
            return (middle_label,)

        k = mocked_kernel.k
        k.globals["middle_app"] = middle_app
        k.globals["leaf_app"] = leaf_app

        await k.run(
            [
                ExecuteCellCommand(
                    cell_id=CellId_t("0"),
                    code="embedding = await middle_app.embed(defs={'leaf_app': leaf_app})",
                ),
                ExecuteCellCommand(
                    cell_id=CellId_t("1"),
                    code="root_label = embedding.defs['middle_label']",
                ),
            ]
        )

        assert k.globals["root_label"] == "Middle(Count = 0)"
        leaf_widget = (
            k.globals["embedding"].defs["leaf_embed"].defs["widget"].widget
        )
        model_id = WidgetModelId(leaf_widget.comm.comm_id)

        await k.router.dispatch(
            ModelCommand(
                model_id=model_id,
                message=ModelCustomMessage(content={"event": "click"}),
                buffers=[],
            )
        )
        assert k.globals["root_label"] == "Middle(Count = 1)"

    async def test_embedded_via_module_attribute_refreshes_parent(
        self, mocked_kernel: MockedKernel
    ) -> None:
        k = mocked_kernel.k
        mod = types.ModuleType("embedded_mod")
        mod.app = _make_click_widget_app(wrap_ui=True)  # type: ignore[attr-defined]
        k.globals["embedded_mod"] = mod

        await k.run(
            [
                ExecuteCellCommand(
                    cell_id=CellId_t("0"),
                    code="embedding = await embedded_mod.app.embed()",
                ),
                ExecuteCellCommand(
                    cell_id=CellId_t("1"),
                    code="label = embedding.defs['label']",
                ),
            ]
        )

        assert k.globals["label"] == "Count = 0"
        model_id = WidgetModelId(
            k.globals["embedding"].defs["widget"].widget.comm.comm_id
        )

        await k.router.dispatch(
            ModelCommand(
                model_id=model_id,
                message=ModelCustomMessage(content={"event": "click"}),
                buffers=[],
            )
        )
        assert k.globals["label"] == "Count = 1"
