# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import copy
import gc
import pathlib
import sys
import textwrap
import weakref
from contextlib import ExitStack
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock, Mock, patch

import msgspec
import pytest

from marimo._ast.compiler import compile_cell
from marimo._ast.variables import is_mangled_local
from marimo._config.config import DEFAULT_CONFIG
from marimo._config.config_schema import MarimoConfig
from marimo._dependencies.dependencies import DependencyManager
from marimo._messaging.cell_output import CellChannel
from marimo._messaging.errors import (
    ANCESTOR_RAISED,
    CycleError,
    Error,
    MarimoExceptionRaisedError,
    MarimoInternalError,
    MarimoStrictExecutionError,
    MarimoSyntaxError,
    MultipleDefinitionError,
)
from marimo._messaging.notification import (
    CellNotification,
    ExecutionNotification,
    RemoveUIElementsNotification,
    VariablesNotification,
    VariableValuesNotification,
)
from marimo._messaging.serde import deserialize_kernel_message
from marimo._plugins.ui._core.ids import IDProvider
from marimo._plugins.ui._core.ui_element import UIElement
from marimo._runtime.commands import (
    CreateNotebookCommand,
    DeleteCellCommand,
    EditCellsCommand,
    ExecuteCellCommand,
    UpdateCellConfigCommand,
    UpdateUIElementCommand,
)
from marimo._runtime.context import get_context
from marimo._runtime.dataflow import EdgeWithVar
from marimo._runtime.runtime import (
    Kernel,
    launch_kernel,
    notebook_dir,
    notebook_location,
)
from marimo._runtime.scratch import SCRATCH_CELL_ID
from marimo._types.ids import CellId_t
from marimo._utils.parse_dataclass import parse_raw
from tests._messaging.mocks import MockStderr, MockStream
from tests._runtime._helpers.factories import default_app_metadata
from tests._runtime._helpers.session import mocked_kernel_session
from tests.conftest import ExecReqProvider, MockedKernel, mock_pyodide
from tests.performance import assert_call_budget

if TYPE_CHECKING:
    from collections.abc import Coroutine, Sequence

    from marimo._ast.cell import CellImpl


def _check_edges(error: Error, expected_edges: Sequence[EdgeWithVar]) -> None:
    assert isinstance(error, CycleError)
    assert len(error.edges_with_vars) == len(expected_edges)
    for edge in expected_edges:
        assert edge in error.edges_with_vars


HAS_SQL = DependencyManager.duckdb.has() and DependencyManager.polars.has()


class TestExecution:
    async def test_shared_descendant_disposed_once(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        left = exec_req.get("x = 1")
        right = exec_req.get("y = 2")
        leaf = exec_req.get("z = x + y")
        await any_kernel.run([left, right, leaf])

        item = Mock()
        item.dispose.return_value = False  # Retry on the next lifecycle.
        ctx = get_context()
        ctx.cell_lifecycle_registry.inject(leaf.cell_id, item)
        for expected_calls in (1, 2):
            await any_kernel.run([left, right])
            assert item.dispose.call_count == expected_calls
            item.dispose.assert_called_with(context=ctx, deletion=False)

    async def test_expected_gloals(self, any_kernel: Kernel):
        k = any_kernel
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0", code="assert __file__; success = 1"
                )
            ]
        )
        expected_globals = {
            "__builtin__",
            "__doc__",
            "__file__",
            "__marimo__",
            "__name__",
            "__package__",
            "__loader__",
            "__spec__",
        }
        assert not (expected_globals - set(k.globals.keys()))
        assert k.globals["success"] == 1

    @pytest.mark.parametrize(
        ("body", "result"),
        [
            ("x = 0\ndef value(self):\n    return x", "C().value()"),
            ("def value(self):\n    return x\nx = 0", "C().value()"),
            ("x = 0\nvalue = lambda self: x", "C().value()"),
            ("x = 0\nvalues = [x for _ in (0,)]", "C.values[0]"),
        ],
    )
    async def test_class_nested_scope_reacts_to_global(
        self, k: Kernel, body: str, result: str
    ) -> None:
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x = 10"),
                ExecuteCellCommand(
                    cell_id="1",
                    code="class C:\n"
                    + textwrap.indent(body, "    ")
                    + f"\nresult = {result}",
                ),
            ]
        )
        assert not k.errors
        assert k.globals["result"] == 10

        await k.run([ExecuteCellCommand(cell_id="0", code="x = 20")])
        assert not k.errors
        assert k.globals["result"] == 20

    async def test_method_uses_cell_local_despite_class_attribute(
        self, k: Kernel
    ) -> None:
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code="_x = 10\nclass C:\n    _x = 0\n"
                    "    def value(self):\n        return _x",
                ),
                ExecuteCellCommand(cell_id="1", code="result = C().value()"),
            ]
        )
        assert not k.errors
        assert k.globals["result"] == 10

    @pytest.mark.parametrize(
        ("scope", "call", "result"),
        [
            (
                "class C:\n    _x = 0\n    def value(self):\n        return _x",
                "C().value()",
                20,
            ),
            ("def value():\n    return _x", "value()", 20),
            ("value = lambda: _x", "value()", 20),
            ("values = (_x for _ in (0,))", "next(values)", 20),
            (
                (
                    "def value():\n    def inner():\n        return _x\n"
                    "    global _x\n    return inner()"
                ),
                "value()",
                10,
            ),
            ("class C:\n    value = _x\n    _x = 0", "C.value", 10),
            (
                "def value():\n    class C:\n        v = _x\n    return C.v",
                "value()",
                20,
            ),
            (
                (
                    "def value():\n    class C:\n        v = _x\n"
                    "        try:\n            pass\n"
                    "        except Exception as _x:\n            pass\n"
                    "    return C.v"
                ),
                "value()",
                10,
            ),
        ],
    )
    async def test_private_name_resolves_like_python(
        self, k: Kernel, scope: str, call: str, result: int
    ) -> None:
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code="_x = 10\ndef outer():\n"
                    + textwrap.indent(scope, "    ")
                    + f"\n    _x = 20\n    return {call}\n"
                    "result = outer()",
                ),
            ]
        )
        assert not k.errors
        assert k.globals["result"] == result

    async def test_triangle(self, any_kernel: Kernel) -> None:
        k = any_kernel
        # x
        # x --> y
        # x, y --> z
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x = 1"),
                er1 := ExecuteCellCommand(cell_id="1", code="y = x + 1"),
                er2 := ExecuteCellCommand(cell_id="2", code="z = x + y"),
            ]
        )

        assert not k.errors
        assert k.globals["x"] == 1
        assert k.globals["y"] == 2
        assert k.globals["z"] == 3

        await k.run([ExecuteCellCommand(cell_id="0", code="x = 2")])
        assert not k.graph.cells["0"].stale
        assert k.globals["x"] == 2
        if k.lazy():
            assert k.graph.cells["1"].stale
            assert k.graph.cells["2"].stale
            await k.run([er1])

        assert not k.graph.cells["0"].stale
        assert not k.graph.cells["1"].stale
        assert k.globals["x"] == 2
        assert k.globals["y"] == 3
        if k.lazy():
            assert k.graph.cells["2"].stale
            await k.run([er2])
        assert k.globals["z"] == 5
        assert not k.graph.cells["0"].stale
        assert not k.graph.cells["1"].stale
        assert not k.graph.cells["2"].stale

        await k.run([ExecuteCellCommand(cell_id="1", code="y = 0")])
        assert not k.graph.cells["0"].stale
        assert not k.graph.cells["1"].stale
        assert k.globals["x"] == 2
        assert k.globals["y"] == 0
        if k.lazy():
            assert k.graph.cells["2"].stale
            await k.run([er2])
        assert k.globals["z"] == 2

        await k.delete_cell(DeleteCellCommand(cell_id="1"))
        assert k.globals["x"] == 2
        assert "y" not in k.globals
        if k.lazy():
            assert k.graph.cells["2"].stale
            await k.run([er2])
        assert "z" not in k.globals

        await k.delete_cell(DeleteCellCommand(cell_id="0"))
        assert "x" not in k.globals
        assert "y" not in k.globals
        assert "z" not in k.globals

    async def test_delete_cell_restores_doc(self, any_kernel: Kernel) -> None:
        k = any_kernel
        # Simulate a notebook with a docstring in its header
        k.app_metadata.docstring = "Notebook docstring"
        k.globals["__doc__"] = "Notebook docstring"

        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code='__doc__ = "cell doc"'),
            ]
        )
        assert k.globals["__doc__"] == "cell doc"

        await k.delete_cell(DeleteCellCommand(cell_id="0"))
        assert k.globals["__doc__"] == "Notebook docstring"

    async def test_run_referrers_not_stale(self, any_kernel: Kernel) -> None:
        k = any_kernel
        graph = k.graph

        # Tests that running cells doesn't spuriously mark other cells
        # as stale
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x = 1"),
                er1 := ExecuteCellCommand(cell_id="1", code="x"),
                er2 := ExecuteCellCommand(cell_id="2", code="x"),
            ]
        )
        assert not graph.get_stale()

        await k.run([er1])
        assert not graph.get_stale()

        await k.run([er2])
        assert not graph.get_stale()

    async def test_set_ui_element_value(self, any_kernel: Kernel) -> None:
        k = any_kernel
        await k.run(
            [ExecuteCellCommand(cell_id="0", code="import marimo as mo")]
        )
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="1", code="s = mo.ui.slider(0, 10, value=1); s"
                )
            ]
        )
        await k.run(
            [er2 := ExecuteCellCommand(cell_id="2", code="x = s.value + 1")]
        )
        assert k.globals["x"] == 2

        element_id = k.globals["s"]._id
        await k.set_ui_element_value(
            UpdateUIElementCommand.from_ids_and_values([(element_id, 5)]),
            notify_frontend=False,
        )

        if k.reactive_execution_mode == "lazy":
            assert k.graph.cells["2"].stale
            await k.run([er2])

        assert k.globals["x"] == 6
        assert not k.graph.cells["2"].stale

    async def test_set_ui_element_value_lensed(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        """Test setting the value of a lensed element.

        Make sure reactivity flows through its parent, and that its on_change
        handler is called exactly once.
        """
        k = any_kernel
        await k.run([exec_req.get(code="import marimo as mo")])

        # Create an array and output it ...
        cell_one_code = """
        data = []
        def on_change(v):
            data.append(v)

        array = mo.ui.array(
            [mo.ui.slider(0, 10, value=1, on_change=on_change)]);
        array
        """
        await k.run([exec_req.get(code=cell_one_code)])
        assert not k.errors

        # Reference the array's value
        await k.run([er := exec_req.get(code="x = array.value[0] + 1")])
        assert not k.errors
        assert k.globals["x"] == 2

        # Set a child of the array to 5 ...
        child_id = k.globals["array"][0]._id
        await k.set_ui_element_value(
            UpdateUIElementCommand.from_ids_and_values([(child_id, 5)]),
            notify_frontend=False,
        )

        # Make sure the array and its child are updated
        assert k.globals["array"].value == [5]
        assert k.globals["array"][0].value == 5

        # Make sure the on_change handler got called exactly once
        assert k.globals["data"] == [5]

        if k.lazy():
            assert k.graph.cells[er.cell_id].stale
            await k.run([er])

        # Make sure setting array's child triggered execution of the second
        # cell, which references `array`
        assert k.globals["x"] == 6

    async def test_set_ui_element_value_lensed_bound_child(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        """Test setting the value of a lensed element.

        Make sure reactivity flows through its parent and also to names bound
        to children.
        """
        k = any_kernel
        await k.run([exec_req.get(code="import marimo as mo")])

        cell_one_code = """
        array = mo.ui.array([mo.ui.slider(0, 10, value=1)])
        child = array[0]
        """
        await k.run([exec_req.get(code=cell_one_code)])
        await k.run([er := exec_req.get(code="x = child.value + 1")])

        array_id = k.globals["array"]._id
        await k.set_ui_element_value(
            UpdateUIElementCommand.from_ids_and_values([(array_id, {"0": 5})]),
            notify_frontend=False,
        )
        assert k.globals["array"].value == [5]
        if k.lazy():
            assert k.graph.cells[er.cell_id].stale
            await k.run([er])
        assert k.globals["x"] == 6

    async def test_set_ui_element_value_previews_bound_names(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        k = mocked_kernel.k
        await k.run(
            [
                exec_req.get(code="import marimo as mo"),
                exec_req.get(
                    code="array = mo.ui.array([mo.ui.slider(0, 10, value=1)])"
                ),
            ]
        )
        mocked_kernel.stream.messages.clear()

        await k.set_ui_element_value(
            UpdateUIElementCommand.from_ids_and_values(
                [(k.globals["array"][0]._id, 5)]
            ),
            notify_frontend=False,
        )

        notifications = [
            m
            for m in mocked_kernel.stream.parsed_operations
            if isinstance(m, VariableValuesNotification)
        ]
        assert [(v.name, v.value) for v in notifications[-1].variables] == [
            ("array", "[5]")
        ]

    async def test_set_ui_element_value_lensed_with_state(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        """Test setting value of a lensed element with on_change set_state"""
        k = any_kernel
        await k.run([exec_req.get(code="import marimo as mo")])

        # Create an array and output it ...
        cell_one_code = """
        get_state, set_state = mo.state(None)

        array = mo.ui.array(
            [mo.ui.slider(0, 10, value=1, on_change=set_state),
            mo.ui.slider(0, 10, value=1, on_change=set_state)
        ]);
        """
        await k.run([exec_req.get(code=cell_one_code)])
        await k.run([er := exec_req.get(code="state = get_state()")])

        # Set a child of the array and make sure its on_change handler is
        # called
        child_id = k.globals["array"][0]._id
        await k.set_ui_element_value(
            UpdateUIElementCommand.from_ids_and_values([(child_id, 5)]),
            notify_frontend=False,
        )
        if k.lazy():
            assert k.graph.cells[er.cell_id].stale
            await k.run([er])

        # Make sure the array and its child are updated
        assert k.globals["state"] == 5

    async def test_creation_with_ui_element_value(
        self, any_kernel: Kernel
    ) -> None:
        k = any_kernel
        id_provider = IDProvider(prefix="1")
        await k.instantiate(
            CreateNotebookCommand(
                execution_requests=(
                    ExecuteCellCommand(
                        cell_id="0", code="import marimo as mo"
                    ),
                    ExecuteCellCommand(
                        cell_id="1", code="s = mo.ui.slider(0, 10, value=1)"
                    ),
                ),
                cell_ids=("0", "1"),
                set_ui_element_value_request=UpdateUIElementCommand.from_ids_and_values(
                    [(id_provider.take_id(), 2)]
                ),
                auto_run=True,
            )
        )
        assert k.globals["s"].value == 2

    async def test_instantiate_autorun_false(self, any_kernel: Kernel) -> None:
        k = any_kernel
        await k.instantiate(
            CreateNotebookCommand(
                execution_requests=(
                    ExecuteCellCommand(cell_id="0", code="x=0"),
                    er1 := ExecuteCellCommand(cell_id="1", code="y=x+1"),
                    er2 := ExecuteCellCommand(cell_id="2", code="z=x+2"),
                ),
                cell_ids=("0", "1", "2"),
                set_ui_element_value_request=UpdateUIElementCommand.from_ids_and_values(
                    []
                ),
                auto_run=False,
            )
        )
        assert not k.errors
        assert "x" not in k.globals
        assert "y" not in k.globals
        assert len(k._pending_execution_requests) == 3

        # Expect the first cell to implicitly be included in the run ...
        await k.run([er1])
        assert k.globals["y"] == 1

        # But z should still not be defined
        assert "z" not in k.globals
        assert len(k._pending_execution_requests) == 1

        # After running er2, no cells should be left uninstantiated
        await k.run([er2])
        assert k.globals["z"] == 2
        assert not k._pending_execution_requests

    @pytest.mark.parametrize("auto_run", [False, True])
    @pytest.mark.parametrize(
        "codes",
        [(), ("x = 1",), ("import marimo as mo", 'mo.md("hello")')],
        ids=["empty", "python", "markdown"],
    )
    async def test_instantiate_only_once(
        self,
        mocked_kernel: MockedKernel,
        codes: tuple[str, ...],
        auto_run: bool,
    ) -> None:
        k = mocked_kernel.k
        cells = tuple(
            ExecuteCellCommand(cell_id=CellId_t(str(i)), code=code)
            for i, code in enumerate(codes)
        )
        request = CreateNotebookCommand(
            execution_requests=cells,
            cell_ids=tuple(cell.cell_id for cell in cells),
            set_ui_element_value_request=UpdateUIElementCommand(
                object_ids=[], values=[]
            ),
            auto_run=auto_run,
        )
        await k.instantiate(request)
        mocked_kernel.stream.messages.clear()

        await k.instantiate(request)

        assert mocked_kernel.stream.messages == []
        for cell in cells:
            await k.delete_cell(DeleteCellCommand(cell_id=cell.cell_id))
        mocked_kernel.stream.messages.clear()

        await k.instantiate(request)

        assert mocked_kernel.stream.messages == []
        assert not k.graph.cells
        assert not k._pending_execution_requests

    async def test_instantiate_after_run_stays_initialized(
        self, mocked_kernel: MockedKernel
    ) -> None:
        k = mocked_kernel.k
        await k.run([ExecuteCellCommand(cell_id="a", code="x = 2")])
        request = CreateNotebookCommand(
            execution_requests=(
                ExecuteCellCommand(cell_id="a", code="x = 1"),
            ),
            cell_ids=("a",),
            set_ui_element_value_request=UpdateUIElementCommand(
                object_ids=[], values=[]
            ),
            auto_run=False,
        )
        await k.instantiate(request)
        await k.delete_cell(DeleteCellCommand(cell_id="a"))
        mocked_kernel.stream.messages.clear()

        await k.instantiate(request)

        assert mocked_kernel.stream.messages == []
        assert not k.graph.cells
        assert not k._pending_execution_requests

    async def test_repeated_instantiate_preserves_pending_edits(
        self, mocked_kernel: MockedKernel
    ) -> None:
        k = mocked_kernel.k
        request = CreateNotebookCommand(
            execution_requests=(
                ExecuteCellCommand(cell_id="a", code="x = 1"),
                ExecuteCellCommand(cell_id="b", code="removed = 1"),
            ),
            cell_ids=("a", "b"),
            set_ui_element_value_request=UpdateUIElementCommand(
                object_ids=[], values=[]
            ),
            auto_run=False,
        )
        await k.instantiate(request)
        await k.edit_cells(
            EditCellsCommand(
                codes={"a": "x = 2", "c": "y = x + 1"},
                configs={},
                delete_ids=["b"],
            )
        )
        mocked_kernel.stream.messages.clear()

        await k.instantiate(request)

        assert mocked_kernel.stream.messages == []
        assert not k.graph.cells
        assert {
            cid: pending.code
            for cid, pending in k._pending_execution_requests.items()
        } == {"a": "x = 2", "c": "y = x + 1"}

        await k.run([ExecuteCellCommand(cell_id="d", code="answer = y")])

        assert not k.errors
        assert k.globals["answer"] == 3
        assert "removed" not in k.globals

    async def test_instantiate_autorun_false_run_stale(
        self, any_kernel: Kernel
    ) -> None:
        k = any_kernel
        await k.instantiate(
            CreateNotebookCommand(
                execution_requests=(
                    ExecuteCellCommand(cell_id="0", code="x=0"),
                    ExecuteCellCommand(cell_id="1", code="y=x+1"),
                    ExecuteCellCommand(cell_id="2", code="z=x+2"),
                ),
                cell_ids=("0", "1", "2"),
                set_ui_element_value_request=UpdateUIElementCommand.from_ids_and_values(
                    []
                ),
                auto_run=False,
            )
        )
        assert not k.errors
        assert "x" not in k.globals
        assert "y" not in k.globals
        assert len(k._pending_execution_requests) == 3

        await k.run_stale_cells()
        assert k.globals["y"] == 1
        assert k.globals["z"] == 2
        assert not k._pending_execution_requests

    async def test_instantiate_autorun_false_run_all(
        self, any_kernel: Kernel
    ) -> None:
        k = any_kernel
        await k.instantiate(
            CreateNotebookCommand(
                execution_requests=(
                    er1 := ExecuteCellCommand(cell_id="0", code="x=0"),
                    er2 := ExecuteCellCommand(cell_id="1", code="y=x+1"),
                    er3 := ExecuteCellCommand(cell_id="2", code="z=x+2"),
                ),
                cell_ids=("0", "1", "2"),
                set_ui_element_value_request=UpdateUIElementCommand.from_ids_and_values(
                    []
                ),
                auto_run=False,
            )
        )
        assert not k.errors
        assert "x" not in k.globals
        assert "y" not in k.globals
        assert len(k._pending_execution_requests) == 3

        await k.run([er1, er2, er3])
        assert k.globals["y"] == 1
        assert k.globals["z"] == 2
        assert not k._pending_execution_requests

    async def test_instantiate_autorun_false_set_not_stale(
        self, any_kernel: Kernel
    ) -> None:
        """Tests that cells are set to not stale before they start running."""
        k = any_kernel
        await k.instantiate(
            CreateNotebookCommand(
                execution_requests=(
                    er1 := ExecuteCellCommand(cell_id="0", code="x=0"),
                    ExecuteCellCommand(cell_id="1", code="y=x+1"),
                    ExecuteCellCommand(cell_id="2", code="z=x+2"),
                ),
                cell_ids=("0", "1", "2"),
                set_ui_element_value_request=UpdateUIElementCommand.from_ids_and_values(
                    []
                ),
                auto_run=False,
            )
        )
        assert not k.errors
        assert "x" not in k.globals
        assert "y" not in k.globals
        assert len(k._pending_execution_requests) == 3

        await k.run([er1])
        assert not k.graph.cells[er1.cell_id].stale

    async def test_instantiate_autorun_false_delete_cells(
        self, any_kernel: Kernel
    ) -> None:
        k = any_kernel
        await k.instantiate(
            CreateNotebookCommand(
                execution_requests=(
                    ExecuteCellCommand(cell_id="0", code="x=0"),
                    ExecuteCellCommand(cell_id="1", code="y=x+1"),
                    ExecuteCellCommand(cell_id="2", code="z=x+2"),
                ),
                cell_ids=("0", "1", "2"),
                set_ui_element_value_request=UpdateUIElementCommand.from_ids_and_values(
                    []
                ),
                auto_run=False,
            )
        )
        assert len(k._pending_execution_requests) == 3

        await k.delete_cell(DeleteCellCommand(cell_id="0"))
        assert len(k._pending_execution_requests) == 2

        await k.delete_cell(DeleteCellCommand(cell_id="1"))
        assert len(k._pending_execution_requests) == 1

        await k.delete_cell(DeleteCellCommand(cell_id="2"))
        assert not k._pending_execution_requests

    async def test_instantiate_autorun_false_run_different_code(
        self, any_kernel: Kernel
    ) -> None:
        k = any_kernel
        await k.instantiate(
            CreateNotebookCommand(
                execution_requests=(
                    ExecuteCellCommand(cell_id="0", code="x=0"),
                    er1 := ExecuteCellCommand(cell_id="1", code="y=x+1"),
                    er2 := ExecuteCellCommand(cell_id="2", code="z=x+2"),
                ),
                cell_ids=("0", "1", "2"),
                set_ui_element_value_request=UpdateUIElementCommand.from_ids_and_values(
                    []
                ),
                auto_run=False,
            )
        )
        assert len(k._pending_execution_requests) == 3

        # modify an uninstantiated cell before running it; make sure the old
        # er gets evicted.
        await k.run([ExecuteCellCommand(cell_id="0", code="x = 1")])
        assert len(k._pending_execution_requests) == 2
        assert k.globals["x"] == 1

        await k.run([er1])
        assert len(k._pending_execution_requests) == 1
        assert k.globals["y"] == 2

        await k.run([er2])
        assert not k._pending_execution_requests
        assert k.globals["z"] == 3

    # Test errors in marimo semantics
    async def test_kernel_simultaneous_multiple_definition_error(
        self,
        any_kernel: Kernel,
    ) -> None:
        k = any_kernel
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x=0"),
                ExecuteCellCommand(cell_id="1", code="x=1"),
            ]
        )

        assert "x" not in k.globals
        assert set(k.errors.keys()) == {"0", "1"}
        assert k.errors["0"] == (MultipleDefinitionError("x", ("1",)),)
        assert k.errors["1"] == (MultipleDefinitionError("x", ("0",)),)

    async def test_kernel_new_multiple_definition_does_not_invalidate(
        self,
        any_kernel: Kernel,
    ) -> None:
        k = any_kernel
        await k.run([ExecuteCellCommand(cell_id="0", code="x=0")])
        assert k.globals["x"] == 0
        assert not k.errors

        # cell 0 should not be invalidated by the introduction of cell 1
        await k.run([ExecuteCellCommand(cell_id="1", code="x=0")])
        assert k.globals["x"] == 0
        assert set(k.errors.keys()) == {"1"}
        assert k.errors["1"] == (MultipleDefinitionError("x", ("0",)),)

        # re-running cell 0 should invalidate it
        await k.run([ExecuteCellCommand(cell_id="0", code="x=0")])
        assert "x" not in k.globals
        assert set(k.errors.keys()) == {"0", "1"}
        assert k.errors["0"] == (MultipleDefinitionError("x", ("1",)),)
        assert k.errors["1"] == (MultipleDefinitionError("x", ("0",)),)

    async def test_clear_multiple_definition_error(
        self, any_kernel: Kernel
    ) -> None:
        k = any_kernel
        await k.run(
            [
                er := ExecuteCellCommand(cell_id="0", code="x=0"),
                ExecuteCellCommand(cell_id="1", code="x=1"),
            ]
        )
        assert "x" not in k.globals
        assert set(k.errors.keys()) == {"0", "1"}
        assert k.errors["0"] == (MultipleDefinitionError("x", ("1",)),)
        assert k.errors["1"] == (MultipleDefinitionError("x", ("0",)),)

        # Rename second occurrence of x to y; should eliminate error and run
        # both cells
        await k.run([ExecuteCellCommand(cell_id="1", code="y=1")])
        assert k.globals["y"] == 1
        if k.lazy():
            assert k.graph.cells["0"].stale
            await k.run([er])
        assert not k.graph.cells["0"].stale
        assert k.globals["x"] == 0
        assert not k.errors

    async def test_clear_multiple_definition_error_with_delete(
        self, any_kernel: Kernel
    ) -> None:
        k = any_kernel
        await k.run(
            [
                er := ExecuteCellCommand(cell_id="0", code="x=0"),
                ExecuteCellCommand(cell_id="1", code="x=1"),
            ]
        )
        assert "x" not in k.globals
        assert set(k.errors.keys()) == {"0", "1"}
        assert k.errors["0"] == (MultipleDefinitionError("x", ("1",)),)
        assert k.errors["1"] == (MultipleDefinitionError("x", ("0",)),)

        # issue delete request for cell 1 to clear error and run cell 0
        await k.delete_cell(DeleteCellCommand(cell_id="1"))
        if k.lazy():
            assert k.graph.cells[er.cell_id].stale
            await k.run([er])
        assert not k.graph.cells[er.cell_id].stale
        assert k.globals["x"] == 0
        assert not k.errors

    async def test_new_errors_update_old_ones(
        self, any_kernel: Kernel
    ) -> None:
        k = any_kernel
        await k.run([ExecuteCellCommand(cell_id="0", code="x=0")])
        await k.run([ExecuteCellCommand(cell_id="1", code="x, y = 1, 2")])
        assert set(k.errors.keys()) == {"1"}
        assert k.errors["1"] == (MultipleDefinitionError("x", ("0",)),)

        # errors propagated back to cell 1, even though we are not running it
        await k.run([ExecuteCellCommand(cell_id="2", code="x, y = 3, 4")])
        assert set(k.errors.keys()) == {"1", "2"}
        assert k.errors["1"] == (
            MultipleDefinitionError("x", ("0", "2")),
            MultipleDefinitionError("y", ("2",)),
        )
        assert k.errors["2"] == (
            MultipleDefinitionError("x", ("0", "1")),
            MultipleDefinitionError("y", ("1",)),
        )

        assert k.globals["x"] == 0

    async def test_cycle_error(self, any_kernel: Kernel) -> None:
        k = any_kernel
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x=y"),
                ExecuteCellCommand(cell_id="1", code="y=x"),
                er := ExecuteCellCommand(cell_id="2", code="z = x + 1"),
            ]
        )
        assert "x" not in k.globals
        assert "y" not in k.globals
        if k.execution_type == "strict":
            # 2 isn't valid in strict mode because it will refuse to execute
            # due to missing x.
            assert set(k.errors.keys()) == {"0", "1", "2"}
        else:
            assert set(k.errors.keys()) == {"0", "1"}
        assert len(k.errors["0"]) == 1
        assert len(k.errors["1"]) == 1
        if k.execution_type == "strict":
            assert len(k.errors["2"]) == 1
        _check_edges(
            k.errors["0"][0], [("0", ("x",), "1"), ("1", ("y",), "0")]
        )
        _check_edges(
            k.errors["1"][0], [("0", ("x",), "1"), ("1", ("y",), "0")]
        )

        # break cycle by modifying cell
        await k.run([ExecuteCellCommand(cell_id="1", code="y=1")])
        if k.lazy():
            assert k.graph.cells["0"].stale
            assert k.graph.cells["2"].stale
            await k.run([er])

        assert not k.graph.cells["0"].stale
        assert not k.graph.cells["2"].stale
        assert k.globals["x"] == 1
        assert k.globals["y"] == 1
        assert k.globals["z"] == 2
        assert not k.errors

    async def test_break_cycle_error_with_delete(
        self, any_kernel: Kernel
    ) -> None:
        k = any_kernel
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x=y"),
                ExecuteCellCommand(cell_id="1", code="y=x"),
            ]
        )
        assert "x" not in k.globals
        assert "y" not in k.globals
        assert set(k.errors.keys()) == {"0", "1"}
        assert len(k.errors["0"]) == 1
        assert len(k.errors["1"]) == 1
        _check_edges(
            k.errors["0"][0], [("0", ("x",), "1"), ("1", ("y",), "0")]
        )

        # break cycle by deleting cell
        await k.delete_cell(DeleteCellCommand(cell_id="1"))
        if k.execution_type == "strict":
            # Still invalid in strict mode because y is missing.
            assert set(k.errors.keys()) == {"0"}
            assert isinstance(k.errors["0"][0], MarimoStrictExecutionError)
        else:
            assert not k.errors

    async def test_delete_nonlocal_ok(self, any_kernel: Kernel) -> None:
        k = any_kernel
        if k.execution_type == "strict":
            # `x` does not get removed from memory in strict mode; strict
            # execution is experimental and not widely used nor maintained, so
            # we're okay with this not working.
            pytest.skip(
                "Deleting variables does not work in strict execution."
            )
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x=0"),
                ExecuteCellCommand(cell_id="1", code="del x; y = 1"),
                er := ExecuteCellCommand(cell_id="2", code="z = y + 1"),
            ]
        )
        assert "x" not in k.globals
        assert "y" in k.globals
        assert "z" in k.globals
        assert not k.errors

    async def test_delete_nonlocal_multiple_not_ok(self, k: Kernel) -> None:
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="del x"),
                ExecuteCellCommand(cell_id="1", code="del x"),
            ]
        )
        assert set(k.errors.keys()) == {"0", "1"}
        _check_edges(
            k.errors["0"][0], [("0", ("x",), "1"), ("1", ("x",), "0")]
        )
        _check_edges(
            k.errors["1"][0], [("0", ("x",), "1"), ("1", ("x",), "0")]
        )

    async def test_delete_nonlocal_incremental_ref_raises_name_error(
        self, k: Kernel
    ) -> None:
        await k.run(
            [
                er := ExecuteCellCommand(cell_id="0", code="x=0"),
                ExecuteCellCommand(cell_id="1", code="del x; y = 1"),
            ]
        )
        assert "x" not in k.globals
        assert "y" in k.globals
        assert not k.errors

        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="2",
                    code="""
try:
    z = x + 1
    name_error = False
except NameError:
    name_error = True
""",
                )
            ]
        )
        assert "z" not in k.globals
        assert k.globals["name_error"]

        # Run x's defining cell. This time, cell "2" will run before cell "1".
        await k.run([er])
        assert "x" not in k.globals
        assert "y" in k.globals
        assert k.globals["z"] == 1
        assert not k.globals["name_error"]

    async def test_import_module_as_local_var(
        self, any_kernel: Kernel
    ) -> None:
        # Tests that imported names are mangled but still usable
        k = any_kernel
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code="import sys as _sys; msize = _sys.maxsize",
                ),
            ]
        )
        # _sys mangled, should not be in globals
        assert "_sys" not in k.globals
        assert k.globals["msize"] == sys.maxsize

    async def test_underscore_prefixed_import_in_cell(
        self, any_kernel: Kernel
    ) -> None:
        # An underscore-prefixed `as` alias is cell-local (mangled), but
        # must still resolve when used within the same cell, including in
        # a nested decorator/body scope.
        k = any_kernel
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code=(
                        "import marimo as _mo\n"
                        "@_mo.cache\n"
                        "def f(x):\n"
                        "    return _mo.md(str(x))\n"
                        "msg = f(1)"
                    ),
                ),
            ]
        )
        assert not k.errors, k.errors
        # The alias is cell-local, so it never leaks into globals.
        assert "_mo" not in k.globals
        assert "1" in k.globals["msg"].text

    async def test_underscore_prefixed_import_across_cells_no_conflict(
        self, k: Kernel
    ) -> None:
        # Underscore-prefixed `as` aliases are cell-local/private: two
        # cells may each `import sys as _sys` without triggering a
        # MultipleDefinitionError. Each cell sees its own mangled binding.
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code="import sys as _sys; a = _sys.maxsize",
                ),
                ExecuteCellCommand(
                    cell_id="1",
                    code="import sys as _sys; b = _sys.maxsize",
                ),
            ]
        )
        assert not k.errors, k.errors
        assert k.globals["a"] == sys.maxsize
        assert k.globals["b"] == sys.maxsize
        # The private alias is not promoted to a graph def.
        assert "_sys" not in k.globals

    async def test_no_alias_underscore_import_nested_scope(
        self, any_kernel: Kernel
    ) -> None:
        # Regression for #9151 (MO-5835): a no-alias underscore import
        # (`from pkg import _name`) keeps its raw name — the user cannot
        # control the package's symbol name — so references to it in
        # nested scopes (function bodies, decorators, class bases) must
        # stay raw as well, not be mangled to `_cell_<id>_name`.
        k = any_kernel
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code=(
                        "from marimo import _ast\n"
                        "top = _ast.__name__\n"
                        "def g():\n"
                        "    return _ast.__name__\n"
                        "nested = g()"
                    ),
                ),
            ]
        )
        assert not k.errors, k.errors
        assert k.globals["top"] == "marimo._ast"
        assert k.globals["nested"] == "marimo._ast"

    async def test_no_alias_underscore_import_is_cell_local(
        self, k: Kernel
    ) -> None:
        # MO-5949: a no-alias underscore import keeps its raw name but is
        # still cell-local — it never becomes a graph definition, so other
        # cells cannot read it.
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code="from marimo import _ast\na = _ast.__name__",
                ),
                ExecuteCellCommand(
                    cell_id="1",
                    code="b = _ast.__name__",
                ),
            ]
        )
        assert k.globals["a"] == "marimo._ast"
        # The import is not shared: the other cell fails with a NameError.
        assert "b" not in k.globals

    async def test_underscore_import_public_alias_is_shared(
        self, k: Kernel
    ) -> None:
        # MO-5949: aliasing an underscore-prefixed import to a name
        # without a leading underscore makes it a regular, shared
        # definition usable across cells.
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code="from marimo import _ast as ast_mod",
                ),
                ExecuteCellCommand(
                    cell_id="1",
                    code="c = ast_mod.__name__",
                ),
            ]
        )
        assert not k.errors, k.errors
        assert k.globals["c"] == "marimo._ast"
        assert "ast_mod" in k.globals

    async def test_cell_transitioned_to_error_is_not_stale(
        self, lazy_kernel: Kernel
    ) -> None:
        k = lazy_kernel
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x=0"),
                ExecuteCellCommand(cell_id="1", code="x"),
            ]
        )

        # make cell 1 stale
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x=1"),
            ]
        )

        # introduce an error to cell 1; it shouldn't be stale
        await k.run(
            [
                ExecuteCellCommand(cell_id="1", code="x=0"),
            ]
        )
        assert set(k.errors.keys()) == {"1"}
        assert not k.graph.cells["1"].stale

    async def test_cell_transitioned_to_syntax_error_is_not_stale(
        self, lazy_kernel: Kernel
    ) -> None:
        k = lazy_kernel
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x=0"),
                ExecuteCellCommand(cell_id="1", code="x"),
            ]
        )

        # make cell 1 stale
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x=1"),
            ]
        )
        cell = k.graph.cells["1"]
        assert cell.stale

        # introduce a syntax error to cell 1; it shouldn't be stale
        await k.run(
            [
                ExecuteCellCommand(cell_id="1", code="x ^ !"),
            ]
        )
        assert set(k.errors.keys()) == {"1"}
        assert isinstance(k.errors["1"][0], MarimoSyntaxError)
        assert k.errors["1"][0].lineno is not None
        assert k.errors["1"][0].lineno == 1
        assert not cell.stale

    async def test_syntax_error_multiline_code(
        self, lazy_kernel: Kernel
    ) -> None:
        """Test that syntax errors on different lines report correct line numbers"""
        k = lazy_kernel

        # Syntax error on line 3 of multiline code
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0", code="x = 1\ny = 2\nz ^ !\nw = 4"
                ),
            ]
        )
        assert set(k.errors.keys()) == {"0"}
        assert isinstance(k.errors["0"][0], MarimoSyntaxError)
        assert k.errors["0"][0].lineno is not None
        assert k.errors["0"][0].lineno == 3

    async def test_syntax_error_line_zero(self, lazy_kernel: Kernel) -> None:
        """Test edge case where syntax error might be on line 0"""
        k = lazy_kernel

        # Single line syntax error (should be line 1)
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="!"),
            ]
        )
        assert set(k.errors.keys()) == {"0"}
        assert isinstance(k.errors["0"][0], MarimoSyntaxError)
        assert k.errors["0"][0].lineno is not None
        # Python reports line numbers starting from 1
        assert k.errors["0"][0].lineno >= 1

    async def test_syntax_error_hint_pip_install(
        self, any_kernel: Kernel
    ) -> None:
        """Test that !pip commands show package manager hint"""
        k = any_kernel
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="!pip install pandas"),
            ]
        )
        assert set(k.errors.keys()) == {"0"}
        assert isinstance(k.errors["0"][0], MarimoSyntaxError)
        assert "package manager panel" in k.errors["0"][0].msg

    async def test_syntax_error_hint_shell_command(
        self, any_kernel: Kernel
    ) -> None:
        """Test that shell commands (not pip) show os.subprocess hint"""
        k = any_kernel
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="!ls -la"),
            ]
        )
        assert set(k.errors.keys()) == {"0"}
        assert isinstance(k.errors["0"][0], MarimoSyntaxError)
        assert "os.subprocess" in k.errors["0"][0].msg

    async def test_syntax_error_hint_ipython_magic(
        self, any_kernel: Kernel
    ) -> None:
        """Test that IPython magic commands show unsupported hint"""
        k = any_kernel
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="%timeit x = 1"),
            ]
        )
        assert set(k.errors.keys()) == {"0"}
        assert isinstance(k.errors["0"][0], MarimoSyntaxError)
        assert "IPython magic commands" in k.errors["0"][0].msg
        assert "not supported" in k.errors["0"][0].msg

    async def test_child_of_errored_cell_with_error_not_stale(
        self,
        any_kernel: Kernel,
    ) -> None:
        k = any_kernel
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x=0"),
            ]
        )

        # multiple definition error
        await k.run(
            [
                ExecuteCellCommand(cell_id="1", code="y; x=1"),
            ]
        )

        # 0 also has a multiple definition error; 1 now depends on 0, but it
        # is errored and its error is up-to-date, so don't mark it as stale.
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="y = 0; x=1"),
            ]
        )

        assert "x" not in k.globals
        assert set(k.errors.keys()) == {"0", "1"}
        assert not k.graph.cells["1"].stale

    async def test_setup_runs(self, any_kernel: Kernel) -> None:
        k = any_kernel
        from marimo._ast.names import SETUP_CELL_NAME

        await k.run(
            [
                ExecuteCellCommand(cell_id=SETUP_CELL_NAME, code="x=0"),
                # NB. no explicit tie from setup to er.
                er := ExecuteCellCommand(cell_id="1", code="y=1"),
            ]
        )
        assert not k.graph.get_stale()
        assert k.globals["x"] == 0
        assert k.globals["y"] == 1
        assert not k.errors

        await k.run([ExecuteCellCommand(cell_id=SETUP_CELL_NAME, code="x=")])
        assert SETUP_CELL_NAME not in k.graph.cells
        assert "1" in k.graph.cells
        assert "x" not in k.globals
        if k.lazy():
            # Opinionated - but because setup is not a true root, it should not
            # invalidate other cells unless there is explicitly a tie.
            assert k.graph.get_stale() == set()
            await k.run([er])
        assert not k.graph.get_stale()
        assert "y" in k.globals

        # fix syntax error
        await k.run([ExecuteCellCommand(cell_id=SETUP_CELL_NAME, code="x=0")])
        assert k.globals["x"] == 0
        assert SETUP_CELL_NAME in k.graph.cells
        assert "1" in k.graph.cells
        assert not k.errors
        if k.lazy():
            # Wasn't stale previously
            assert k.graph.get_stale() == set()
            await k.run([er])
        assert not k.graph.get_stale()
        assert k.globals["y"] == 1

        # set setup to stale
        k.graph.cells[SETUP_CELL_NAME].set_stale(True)
        await k.run([er])
        # Should have run!
        assert not k.graph.get_stale()

    async def test_syntax_error(self, any_kernel: Kernel) -> None:
        k = any_kernel
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x=0"),
                er := ExecuteCellCommand(cell_id="1", code="x; y = 1"),
            ]
        )
        assert not k.graph.get_stale()
        assert k.globals["x"] == 0
        assert k.globals["y"] == 1
        assert not k.errors

        await k.run([ExecuteCellCommand(cell_id="0", code="x=")])
        assert "0" not in k.graph.cells
        assert "1" in k.graph.cells
        assert "x" not in k.globals
        if k.lazy():
            assert k.graph.get_stale() == {er.cell_id}
            await k.run([er])
        assert not k.graph.get_stale()
        assert "y" not in k.globals

        # fix syntax error
        await k.run([ExecuteCellCommand(cell_id="0", code="x=0")])
        assert k.globals["x"] == 0
        assert "0" in k.graph.cells
        assert "1" in k.graph.cells
        assert not k.errors
        if k.lazy():
            assert k.graph.get_stale() == {er.cell_id}
            await k.run([er])
        assert not k.graph.get_stale()
        assert k.globals["y"] == 1

    async def test_cell_state_invalidated(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        graph = k.graph
        await k.run(
            [
                er_1 := exec_req.get("x = 0"),
                er_2 := exec_req.get("x; y = 1"),
            ]
        )
        assert k.globals["y"] == 1
        assert not graph.get_stale()

        # "y" should not be computed, and its global state should have been
        # invalidated
        await k.run(
            [ExecuteCellCommand(er_1.cell_id, "x = 0; raise RuntimeError")]
        )
        if k.lazy():
            assert graph.get_stale() == {er_2.cell_id}
            # running er_2 will redefine y; this is different from the
            # behavior of a non-lazy kernel, which doesn't run er_2
            # but instead invalidates it on exception raised
        else:
            assert not graph.get_stale()
            assert "y" not in k.globals

    async def test_set_ui_element_value_with_cell_run(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        graph = k.graph
        # This test imports a cell from another notebook that defines a UI
        # element It then sets a value on the UI element, and makes sure that
        # reactivity flows through the defs mapping that is returned
        await k.run(
            [
                exec_req.get(
                    "from runtime_data.cell_ui_element import make_slider"
                ),
                exec_req.get("import weakref"),
                exec_req.get("_, defs = make_slider.run()"),
                exec_req.get("_, second_defs = make_slider.run()"),
                exec_req.get(
                    """
                        class namespace:
                            ...
                        ns = namespace()
                        ns.count = 0
                        ref = weakref.ref(ns)
                        """
                ),
                er := exec_req.get("slider_value = defs['slider'].value + 1"),
                exec_req.get("second_defs; ref().count += 1"),
            ]
        )
        assert k.globals["defs"]["slider"].value == 0
        assert k.globals["ns"].count == 1
        assert k.globals["slider_value"] == 1
        element_id = k.globals["defs"]["slider"]._id

        await k.set_ui_element_value(
            UpdateUIElementCommand.from_ids_and_values([(element_id, 5)]),
            notify_frontend=False,
        )
        assert k.globals["defs"]["slider"].value == 5
        if k.lazy():
            assert graph.get_stale() == {er.cell_id}
            await k.run([er])
        assert not graph.get_stale()
        assert k.globals["slider_value"] == 6
        # reactive execution on the slider in `defs` shouldn't trigger reactive
        # execution on `second_defs`
        assert k.globals["ns"].count == 1

    async def test_set_ui_element_value_not_found_doesnt_fail(
        self,
        any_kernel: Kernel,
    ) -> None:
        # smoke test -- this shouldn't raise an exception
        k = any_kernel
        await k.set_ui_element_value(
            UpdateUIElementCommand.from_ids_and_values(
                [("does not exist", None)]
            ),
            notify_frontend=False,
        )

    async def test_interrupt(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        er = exec_req.get(
            """
            from marimo._runtime.control_flow import MarimoInterrupt

            tries = 0
            while tries < 5:
                try:
                    raise MarimoInterrupt
                except Exception:
                    ...
                tries += 1
            """
        )
        await k.run([er])
        # make sure the interrupt wasn't caught by the try/except
        assert k.globals["tries"] == 0

    async def test_interrupt_cancels_old_run_requests(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        er_interrupt = exec_req.get(
            """
            from marimo._runtime.control_flow import MarimoInterrupt

            tries = 0
            while tries < 5:
                try:
                    raise MarimoInterrupt
                except Exception:
                    ...
                tries += 1
            """
        )
        er_other = exec_req.get("x = 0")
        # set a timestamp that's guaranteed to be less than the time
        # of the interrupt -- so er_other shouldn't run
        er_other.timestamp = -1
        await k.run([er_interrupt])
        # make sure the interrupt wasn't caught by the try/except
        assert k.globals["tries"] == 0
        await k.run([er_other])
        assert er_other.cell_id not in k.graph.cells
        assert "x" not in k.globals

    async def test_running_in_notebook(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run(
            [
                exec_req.get(
                    "import marimo as mo; in_nb = mo.running_in_notebook()"
                )
            ]
        )
        assert k.globals["in_nb"]

    async def test_file_path(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run(
            [
                exec_req.get("import marimo as mo"),
                exec_req.get("x = __file__"),
            ]
        )

        assert "pytest" in k.globals["x"]

    async def test_notebook_dir(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run(
            [
                exec_req.get("import marimo as mo"),
                exec_req.get("x = mo.notebook_dir()"),
            ]
        )
        assert "x" in k.globals
        assert k.globals["x"] is not None

    async def test_notebook_location(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run(
            [
                exec_req.get("import marimo as mo"),
                exec_req.get("loc = mo.notebook_location()"),
                exec_req.get("dir = mo.notebook_dir()"),
            ]
        )
        assert "loc" in k.globals
        assert k.globals["loc"] is not None
        assert "dir" in k.globals
        assert k.globals["dir"] is not None

    @pytest.mark.skipif(
        sys.platform == "win32", reason="Windows paths behave differently"
    )
    @mock_pyodide(
        js=Mock(
            location="https://marimo-team.github.io/marimo-gh-pages-template/notebooks/assets/worker-BxJ8HeOy.js"
        ),
    )
    async def test_notebook_location_for_pyodide(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel

        await k.run(
            [exec_req.get("import marimo as mo; loc = mo.notebook_location()")]
        )
        assert (
            str(k.globals["loc"])
            == "https://marimo-team.github.io/marimo-gh-pages-template/notebooks"
        )
        assert (
            str(k.globals["loc"] / "public" / "data.csv")
            == "https://marimo-team.github.io/marimo-gh-pages-template/notebooks/public/data.csv"
        )

    async def test_notebook_dir_for_unnamed_notebook(
        self, tmp_path: pathlib.Path, exec_req: ExecReqProvider
    ) -> None:
        filename = str(tmp_path / "notebook.py")
        try:
            with mocked_kernel_session(
                app_metadata=default_app_metadata(filename=filename),
            ) as tk:
                await tk.kernel.run(
                    [
                        exec_req.get("import marimo as mo"),
                        exec_req.get("x = mo.notebook_dir() / 'foo.csv'"),
                    ]
                )
                assert str(tk.kernel.globals["x"]).endswith("foo.csv")
        finally:
            if str(tmp_path) in sys.path:
                sys.path.remove(str(tmp_path))

    async def test_pickle(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run(
            [
                exec_req.get("import pickle"),
                exec_req.get(
                    """
                    def foo():
                        ...

                    pickle_output = None
                    pickle_output = pickle.dumps(foo)
                    post_pickle_var = 1
                    """
                ),
            ]
        )
        assert not k.errors
        assert "post_pickle_var" in k.globals
        assert k.globals["post_pickle_var"] == 1
        assert k.globals["pickle_output"] is not None

    def test_sys_path_updated(self, tmp_path: pathlib.Path) -> None:
        filename = str(tmp_path / "notebook.py")
        try:
            with mocked_kernel_session(
                app_metadata=default_app_metadata(filename=filename),
            ):
                assert str(tmp_path) in sys.path
                assert str(tmp_path) == sys.path[0]
        finally:
            if str(tmp_path) in sys.path:
                sys.path.remove(str(tmp_path))

    def test_sys_argv_updated(self, tmp_path: pathlib.Path) -> None:
        old_argv = sys.argv
        filename = str(tmp_path / "notebook.py")
        try:
            with mocked_kernel_session(
                app_metadata=default_app_metadata(
                    filename=filename, argv=["foo", "bar"]
                ),
            ):
                assert len(sys.argv) == 3
                assert filename == sys.argv[0]
                assert sys.argv[1] == "foo"
                assert sys.argv[2] == "bar"
        finally:
            sys.argv = old_argv
            if str(tmp_path) in sys.path:
                sys.path.remove(str(tmp_path))

    def test_sys_argv_not_updated_when_none(
        self, tmp_path: pathlib.Path
    ) -> None:
        argv = sys.argv
        filename = str(tmp_path / "notebook.py")
        try:
            with mocked_kernel_session(
                app_metadata=default_app_metadata(filename=filename),
            ):
                assert argv == sys.argv
        finally:
            # restore argv in case test failed or accidentally mutated it
            sys.argv = argv
            if str(tmp_path) in sys.path:
                sys.path.remove(str(tmp_path))

    async def test_sys_path_updated_with_exec_req(
        self, tmp_path: pathlib.Path, exec_req: ExecReqProvider
    ) -> None:
        custom_path = pathlib.Path("some") / "path"
        filename = tmp_path / "notebook.py"

        try:
            user_config = {
                **DEFAULT_CONFIG.to_dict(),
                "runtime": {
                    **DEFAULT_CONFIG.runtime.to_dict(),
                    "pythonpath": [str(custom_path)],
                },
            }
            with mocked_kernel_session(
                app_metadata=default_app_metadata(filename=str(filename)),
                user_config=MarimoConfig.from_dict(user_config),
            ) as tk:
                await tk.kernel.run(
                    [
                        exec_req.get("import sys"),
                        exec_req.get("paths = list(sys.path)"),
                    ]
                )
                assert str(custom_path) in tk.kernel.globals["paths"]
                assert str(filename.parent) in tk.kernel.globals["paths"]
        finally:
            if str(tmp_path) in sys.path:
                sys.path.remove(str(tmp_path))
            if str(custom_path) in sys.path:
                sys.path.remove(str(custom_path))

    async def test_set_config_before_registering_cell(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        er_1 = exec_req.get("x = 0")
        await k.set_cell_config(
            UpdateCellConfigCommand(configs={er_1.cell_id: {"disabled": True}})
        )
        await k.run([er_1])
        assert k.graph.cells[er_1.cell_id].config.disabled
        assert "x" not in k.globals

    async def test_run_code_with_nbsp(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        # u00A0 is a non-breaking space (nbsp), which gets inserted on some
        # platforms/browsers; marimo converts these characters to spaces ...
        code = "x \u00a0 = 10"
        await k.run([exec_req.get(code)])
        assert not k.errors
        assert k.globals["x"] == 10

    @staticmethod
    async def test_exception_not_captured(
        any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel

        await k.run(
            [
                er_1 := exec_req.get(
                    """
                    exc = None
                    try:
                        1 / 0
                    except ZeroDivisionError as exc:
                        e = exc
                    """
                ),
            ]
        )
        assert not k.errors
        assert "exc" not in k.globals
        assert "exc" not in k.graph.cells[er_1.cell_id].refs
        assert "exc" in k.graph.cells[er_1.cell_id].defs
        assert "e" in k.globals
        assert isinstance(k.globals["e"], ZeroDivisionError)

    @staticmethod
    async def test_exception_scope_not_captured(
        any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel

        await k.run(
            [
                er_1 := exec_req.get(
                    """
                    try:
                        1 / 0
                    except ZeroDivisionError as exc:
                        e = exc
                        exc = e
                    """
                ),
            ]
        )
        assert not k.errors
        assert "exc" not in k.globals
        assert "exc" not in k.graph.cells[er_1.cell_id].refs
        assert "exc" not in k.graph.cells[er_1.cell_id].defs
        assert "e" in k.globals

    @staticmethod
    async def test_runtime_name_error_reference_caught(
        execution_kernel: Kernel,
    ) -> None:
        k = execution_kernel
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code=textwrap.dedent(
                        """
                    try:
                        R = R # Causes error since no def
                        C = 0 # Inaccessible
                    except:
                        pass
                    """
                    ),
                ),
                ExecuteCellCommand(
                    cell_id="1",
                    code=textwrap.dedent(
                        """
                    C
                    """
                    ),
                ),
            ]
        )
        # Runtime error expected- since not a kernel error check stderr
        assert "C" not in k.globals
        stream = MockStream(k.stream)
        stderr = MockStderr(k.stderr)
        errors = [
            m["output"]["data"][0]["msg"]
            for m in stream.operations
            if m.get("output") and m["output"]["channel"] == "marimo-error"
        ]
        if k.execution_type == "strict":
            assert "name `R` is referenced before definition." in errors[0]
            assert "This cell wasn't run" in errors[-1]
        else:
            assert (
                "Name `C` is not defined. It was expected to be defined in"
                in errors[-1]
            )
            assert "NameError" in stderr.messages[0]
            assert "NameError" in stderr.messages[-1]

    @staticmethod
    async def test_run_scratch(mocked_kernel: MockedKernel) -> None:
        k = mocked_kernel.k
        await k.run_scratchpad("x = 1; x")
        # Has no errors
        assert not k.errors
        stream = MockStream(mocked_kernel.stream)
        messages = [m for m in stream.operations if m["op"] == "cell-op"]
        (m1, m2, m3, m4) = messages
        assert all(m["cell_id"] == SCRATCH_CELL_ID for m in messages)
        assert m1["status"] == "queued"
        assert m2["status"] == "running"
        assert m3["status"] is None
        assert m3["output"]["data"] == "<pre class='text-xs'>1</pre>"
        assert m4["status"] == "idle"
        # Does not pollute globals
        assert "x" not in k.globals

    @staticmethod
    async def test_run_scratch_owns_lifecycle_items(
        mocked_kernel: MockedKernel,
    ) -> None:
        # The scratchpad cell is not in the notebook graph, yet it owns what
        # it creates.
        k = mocked_kernel.k
        await k.run_scratchpad(
            "from marimo._output.data import data as mo_data\n"
            'vfile = mo_data.any_data(b"hello", ext="txt")'
        )
        assert not mocked_kernel.stderr.messages, mocked_kernel.stderr
        ctx = get_context()
        assert SCRATCH_CELL_ID in ctx.cell_lifecycle_registry.registry
        assert len(ctx.virtual_file_registry.registry) == 1

    @staticmethod
    async def test_run_scratch_with_other_globals(
        mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        k = mocked_kernel.k
        await k.run(
            [
                exec_req.get(
                    """
                    z = 10
                    """
                ),
            ]
        )

        await k.run_scratchpad("y = z * 2; y")
        # Has no errors
        assert not k.errors
        stream = MockStream(mocked_kernel.stream)
        output_message = next(
            m for m in reversed(stream.operations) if m.get("output")
        )
        assert (
            output_message["output"]["data"] == "<pre class='text-xs'>20</pre>"
        )
        assert "z" in k.globals
        # Does not pollute globals
        assert "y" not in k.globals

    @staticmethod
    async def test_run_scratch_can_temporarily_overwrite_globals(
        mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        k = mocked_kernel.k
        await k.run(
            [
                exec_req.get(
                    """
                    z = 10
                    """
                ),
            ]
        )

        await k.run_scratchpad("z = 20; z")
        # Has no errors
        assert not k.errors
        stream = MockStream(mocked_kernel.stream)
        output_message = next(
            m for m in reversed(stream.operations) if m.get("output")
        )
        assert (
            output_message["output"]["data"] == "<pre class='text-xs'>20</pre>"
        )
        assert "z" in k.globals
        # Does not pollute globals, reverts back to 10
        assert k.globals["z"] == 10

    @staticmethod
    async def test_run_scratch_with_mo_cache_decorator(
        mocked_kernel: MockedKernel,
    ) -> None:
        """Regression test: @mo.cache decoration inside the scratchpad must
        not raise `KeyError: '__scratch__'`.

        Before the fix that registers SCRATCH_CELL_ID in the kernel's main
        graph during run_scratchpad, the cache decorator's `_set_context`
        crashed at `graph.cells[cell_id]` because `__scratch__` lived only
        in the Runner's local graph, never in `self.graph`.
        """
        k = mocked_kernel.k
        await k.run_scratchpad(
            "import marimo as mo\n@mo.cache\ndef f(x): return x * 2\nf(3)"
        )
        # No KeyError leaked
        assert not any(
            "__scratch__" in m for m in mocked_kernel.stderr.messages
        )
        # __scratch__ does not linger in the main graph after teardown
        assert SCRATCH_CELL_ID not in k.graph.cells
        # Scratchpad does not pollute globals
        assert "f" not in k.globals

    @staticmethod
    async def test_run_scratch_with_persistent_cache_context(
        mocked_kernel: MockedKernel,
        tmp_path: pathlib.Path,
    ) -> None:
        """Regression test: `with mo.persistent_cache(...)` in scratchpad
        must not raise CacheException via the parallel
        `_cache_context.trace` code path.
        """
        k = mocked_kernel.k
        await k.run_scratchpad(
            "import marimo as mo\n"
            "from pathlib import Path\n"
            f"with mo.persistent_cache('scratch_test', save_path=Path({str(tmp_path)!r})):\n"
            "    x = sum(range(100))\n"
            "x"
        )
        assert not any(
            "CacheException" in m or "Could not resolve cell" in m
            for m in mocked_kernel.stderr.messages
        )
        assert SCRATCH_CELL_ID not in k.graph.cells

    @staticmethod
    async def test_run_scratch_with_mo_cache_cleans_up_after_crash(
        mocked_kernel: MockedKernel,
    ) -> None:
        """Regression test: if the scratchpad raises AFTER decorating,
        `__scratch__` is still unregistered from the kernel graph (the
        `try/finally` correctness guard).
        """
        k = mocked_kernel.k
        await k.run_scratchpad(
            "import marimo as mo\n"
            "@mo.cache\n"
            "def f(x): return x * 2\n"
            "raise RuntimeError('intentional')"
        )
        assert SCRATCH_CELL_ID not in k.graph.cells

    async def test_rename(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run([er := exec_req.get("x = __file__")])
        assert "pytest" in k.globals["x"]
        await k.rename_file("foo")
        if k.lazy():
            assert "pytest" in k.globals["x"]
            assert k.graph.get_stale() == {er.cell_id}
            await k.run([er])
        assert k.globals["x"] == "foo"

    async def test_temporaries_deleted(
        self, k: Kernel, exec_req: ExecReqProvider
    ) -> None:
        await k.run([er := exec_req.get("_x = 1")])
        assert not any(is_mangled_local(name) for name in k.globals)

    async def test_temporary_closed_over_by_function_not_deleted(
        self, k: Kernel, exec_req: ExecReqProvider
    ) -> None:
        await k.run([exec_req.get("_x = 1\ndef fn():\n    return _x")])
        assert k.globals["fn"]() == 1

    async def test_temporary_closed_over_by_lambda_not_deleted(
        self, k: Kernel, exec_req: ExecReqProvider
    ) -> None:
        await k.run([exec_req.get("_x = 1\nlam = lambda: _x")])
        assert k.globals["lam"]() == 1

    async def test_temporary_closed_over_by_class_not_deleted(
        self, k: Kernel, exec_req: ExecReqProvider
    ) -> None:
        await k.run(
            [
                exec_req.get(
                    "_x = 1\nclass C:\n    def m(self):\n        return _x"
                )
            ]
        )
        assert k.globals["C"]().m() == 1

    async def test_transitive_temporary_closed_over_not_deleted(
        self, k: Kernel, exec_req: ExecReqProvider
    ) -> None:
        # `foo` closes over the private helper `_helper`, which in turn closes
        # over `_data`; both temporaries must survive for `foo` to be callable.
        await k.run(
            [
                exec_req.get(
                    "_data = 1\n"
                    "def _helper():\n    return _data\n"
                    "def foo():\n    return _helper()"
                )
            ]
        )
        assert k.globals["foo"]() == 1

    async def test_temporary_last_expression_retained_as_output(
        self, k: Kernel
    ) -> None:
        # A cell whose last expression is a temporary UI element: the temporary
        # is deleted from globals, but the kernel should hang on to a reference.
        # This is needed for RPCs in particular.
        await k.run(
            [ExecuteCellCommand(cell_id="0", code="import marimo as mo")]
        )
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="1",
                    code="_s = mo.ui.slider(0, 10, value=1); _s",
                )
            ]
        )
        # The temporary is gone from globals ...
        assert not any(is_mangled_local(name) for name in k.globals)
        # ... but the kernel retains it as the cell's output.
        output = k.graph.cells["1"].output
        assert isinstance(output, UIElement)
        assert output.value == 1

    async def test_private_recursive_function(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        """Regression test for MO-5426: underscore-prefixed recursive function
        should be able to call itself within the same cell."""
        k = any_kernel
        await k.run(
            [
                er := exec_req.get(
                    """
                    def _recurse(n):
                        if n > 0:
                            return 1 + _recurse(n - 1)
                        else:
                            return 0

                    result = _recurse(3)
                    """
                )
            ]
        )
        cell = k.graph.cells[er.cell_id]
        assert cell.exception is None
        assert k.globals["result"] == 3

    async def test_nested_private_recursive_function(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        """Regression test for #10675."""
        k = any_kernel
        await k.run(
            [
                er := exec_req.get(
                    """
                    def _sum(xs):
                        def _recursive_sum(xs):
                            if not xs:
                                return 0
                            return xs[0] + _recursive_sum(xs[1:])

                        return _recursive_sum(xs)
                    result = _sum([1, 2, 3, 4, 5])
                    """
                )
            ]
        )
        cell = k.graph.cells[er.cell_id]
        assert cell.exception is None
        assert k.globals["result"] == 15

    async def test_nested_public_recursive_function(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run(
            [
                exec_req.get(
                    """
                    def sum_values(xs):
                        def _recursive_sum(xs):
                            if not xs:
                                return 0
                            return xs[0] + _recursive_sum(xs[1:])

                        return _recursive_sum(xs)
                    """
                )
            ]
        )
        await k.run(
            [er := exec_req.get("result = sum_values([1, 2, 3, 4, 5])")]
        )
        cell = k.graph.cells[er.cell_id]
        assert cell.exception is None
        assert k.globals["result"] == 15

    async def test_private_recursive_function_local_shadow(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        """A local reassignment inside the function body should shadow the
        outer definition. Result must differ from the real fib to confirm
        the shadow is actually used."""
        k = any_kernel
        await k.run(
            [
                er := exec_req.get(
                    """
                    def _recurse(n):
                        _recurse = lambda x: x
                        if n <= 1:
                            return n
                        return _recurse(n - 1) + _recurse(n - 2)

                    result = _recurse(5)
                    """
                )
            ]
        )
        cell = k.graph.cells[er.cell_id]
        assert cell.exception is None
        # _recurse = lambda x: x (identity) shadows the recursive definition,
        # so _recurse(n-1) + _recurse(n-2) = (n-1) + (n-2) = 2n-3
        # _recurse(5) = (5-1) + (5-2) = 4 + 3 = 7, not fib(5)=5
        assert k.globals["result"] == 7

    async def test_has_run_id(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        k = mocked_kernel.k
        await k.run([exec_req.get("print(2)")])

        stream = MockStream(mocked_kernel.stream)
        cell_notifications = [
            parse_raw(op_data, CellNotification)
            for op_data in stream.operations
            if op_data["op"] == "cell-op"
        ]

        assert (
            len(cell_notifications) == 4
        )  # queued -> running -> output -> idle
        assert cell_notifications[0].run_id is not None
        assert (
            len({notification.run_id for notification in cell_notifications})
            == 1
        )
        assert cell_notifications[1].execution_id is not None
        assert (
            len(
                {
                    notification.execution_id
                    for notification in cell_notifications[1:]
                }
            )
            == 1
        )

    async def test_sync_graph_basic(self, execution_kernel: Kernel) -> None:
        """Test basic synchronization: file changes cell B in A→B→C chain.

        Uses execution_kernel (reactive mode) to test cascade behavior.
        """
        k = execution_kernel
        # Setup: Create initial graph state with dependencies
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x = 1"),
                ExecuteCellCommand(cell_id="1", code="y = x + 1"),
                ExecuteCellCommand(cell_id="2", code="z = y + 1"),
            ]
        )
        assert k.globals["x"] == 1
        assert k.globals["y"] == 2
        assert k.globals["z"] == 3
        assert len(k.graph.cells) == 3

        # Action: Sync with cell 1 changed
        await k.sync_graph(
            cells={"0": "x = 1", "1": "y = x + 10", "2": "z = y + 1"},
            run_ids=["1"],
            delete_ids=[],
        )

        # Verify: Cell 1 and its descendant (2) are re-executed
        assert k.globals["x"] == 1  # unchanged
        assert k.globals["y"] == 11  # updated
        assert k.globals["z"] == 12  # cascaded from y

    async def test_sync_graph_orphaned_cells(self, any_kernel: Kernel) -> None:
        """Test orphaned cell detection: cell in kernel but not file manager."""
        k = any_kernel
        # Setup: Create 3 cells
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x = 1"),
                ExecuteCellCommand(cell_id="1", code="y = x + 1"),
                ExecuteCellCommand(cell_id="2", code="z = y + 1"),
            ]
        )
        assert "z" in k.globals
        assert len(k.graph.cells) == 3

        # Action: Sync with file manager only knowing about cells 0 and 1
        # Cell 2 is orphaned (deleted from file)
        await k.sync_graph(
            cells={"0": "x = 1", "1": "y = x + 1"},
            run_ids=[],
            delete_ids=[],
        )

        # Verify: Cell 2 is automatically deleted
        assert len(k.graph.cells) == 2
        assert "z" not in k.globals
        assert "0" in k.graph.cells
        assert "1" in k.graph.cells
        assert "2" not in k.graph.cells

    async def test_sync_graph_combined_orphan_and_explicit_delete(
        self, any_kernel: Kernel
    ) -> None:
        """Test both orphaned and explicitly deleted cells."""
        k = any_kernel
        # Setup: Kernel has A, B, C, D
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="a = 1"),
                ExecuteCellCommand(cell_id="1", code="b = 2"),
                ExecuteCellCommand(cell_id="2", code="c = 3"),
                ExecuteCellCommand(cell_id="3", code="d = 4"),
            ]
        )
        assert len(k.graph.cells) == 4

        # Action: File manager knows A and C, explicitly deletes B
        # D is orphaned (not in file), B is explicitly deleted
        await k.sync_graph(
            cells={"0": "a = 1", "2": "c = 3"},
            run_ids=[],
            delete_ids=["1"],
        )

        # Verify: Both B and D are deleted, only A and C remain
        assert len(k.graph.cells) == 2
        assert "0" in k.graph.cells
        assert "2" in k.graph.cells
        assert "1" not in k.graph.cells
        assert "3" not in k.graph.cells
        assert "a" in k.globals
        assert "b" not in k.globals
        assert "c" in k.globals
        assert "d" not in k.globals

    async def test_edit_cells_leaves_run_code_to_the_next_run(
        self, any_kernel: Kernel
    ) -> None:
        k = any_kernel
        await k.run([ExecuteCellCommand(cell_id="0", code="x = 1")])

        # Typing in progress is not compiled, so it raises no error.
        await k.edit_cells(
            EditCellsCommand(
                codes={"0": "import ", "1": "y = 3"}, configs={}, delete_ids=[]
            )
        )

        cell = k.graph.cells["0"]
        assert cell.code == "x = 1"
        assert not cell.stale
        assert not k.errors
        assert "y" not in k.globals
        # A cell the kernel has never seen arrives with its first run.
        assert "1" not in k.graph.cells

    async def test_edit_cells_enabling_a_cell_keeps_the_code_the_kernel_holds(
        self, any_kernel: Kernel
    ) -> None:
        k = any_kernel
        await k.run([ExecuteCellCommand(cell_id="0", code="x = 1")])
        await k.set_cell_config(
            UpdateCellConfigCommand(configs={"0": {"disabled": True}})
        )

        await k.edit_cells(
            EditCellsCommand(
                codes={"0": "x = 2"},
                configs={"0": {"disabled": False}},
                delete_ids=[],
            )
        )

        # The edited code is a draft until a run carries it.
        cell = k.graph.cells["0"]
        assert not cell.config.disabled
        assert cell.code == "x = 1"
        assert k.globals["x"] == 1

    async def test_edit_cells_pending_code_runs_as_an_ancestor(
        self, any_kernel: Kernel
    ) -> None:
        k = any_kernel
        await k.instantiate(
            CreateNotebookCommand(
                execution_requests=(
                    ExecuteCellCommand(cell_id="0", code="x = 0"),
                    ExecuteCellCommand(cell_id="1", code="y = x"),
                ),
                cell_ids=("0", "1"),
                set_ui_element_value_request=UpdateUIElementCommand.from_ids_and_values(
                    []
                ),
                auto_run=False,
            )
        )

        await k.edit_cells(
            EditCellsCommand(codes={"0": "x = 5"}, configs={}, delete_ids=[])
        )
        await k.run([ExecuteCellCommand(cell_id="1", code="y = x")])

        assert k.globals["x"] == 5
        assert k.globals["y"] == 5

    async def test_edit_cells_replaces_pending_code(
        self, any_kernel: Kernel
    ) -> None:
        k = any_kernel
        await k.instantiate(
            CreateNotebookCommand(
                execution_requests=(
                    ExecuteCellCommand(cell_id="0", code="x = 0"),
                ),
                cell_ids=("0",),
                set_ui_element_value_request=UpdateUIElementCommand.from_ids_and_values(
                    []
                ),
                auto_run=False,
            )
        )

        await k.edit_cells(
            EditCellsCommand(codes={"0": "x = 5"}, configs={}, delete_ids=[])
        )

        assert k._pending_execution_requests["0"].code == "x = 5"
        assert not k.graph.cells

    async def test_sync_graph_uninstantiated_request_cleanup(
        self, any_kernel: Kernel
    ) -> None:
        """Test cleanup of uninstantiated requests when cells are deleted."""
        k = any_kernel
        # Setup: Instantiate with autorun=False, then run some cells
        await k.instantiate(
            CreateNotebookCommand(
                execution_requests=(
                    ExecuteCellCommand(cell_id="0", code="x = 0"),
                    ExecuteCellCommand(cell_id="1", code="y = 1"),
                    ExecuteCellCommand(cell_id="2", code="z = 2"),
                ),
                cell_ids=("0", "1", "2"),
                set_ui_element_value_request=UpdateUIElementCommand.from_ids_and_values(
                    []
                ),
                auto_run=False,
            )
        )
        assert len(k._pending_execution_requests) == 3

        # Run cells 0 and 1 to add them to graph, keeping cell 2 uninstantiated
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x = 0"),
                ExecuteCellCommand(cell_id="1", code="y = 1"),
            ]
        )
        # Cell 2 is still uninstantiated, cells 0 and 1 are in graph
        assert len(k.graph.cells) == 2
        assert "2" in k._pending_execution_requests

        # Action: Sync with only cell 0, cell 1 is orphaned (deleted from file)
        await k.sync_graph(
            cells={"0": "x = 0"},
            run_ids=[],
            delete_ids=[],
        )

        # Verify: Uninstantiated request and graph entry for cell 1 are cleaned up
        assert len(k.graph.cells) == 1
        assert "0" in k.graph.cells
        assert "1" not in k.graph.cells
        # Cell 1's uninstantiated request should be cleaned up if it existed
        assert "1" not in k._pending_execution_requests
        # Cell 2 still has uninstantiated request (it was never in the graph)
        assert "2" in k._pending_execution_requests

    async def test_sync_graph_run_and_delete_combined(
        self, any_kernel: Kernel
    ) -> None:
        """Test simultaneous run and delete in single sync operation."""
        k = any_kernel
        # Setup: Create A→B→C dependency chain
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x = 1"),
                ExecuteCellCommand(cell_id="1", code="y = x + 1"),
                ExecuteCellCommand(cell_id="2", code="z = y + 1"),
            ]
        )
        assert k.globals["z"] == 3
        assert len(k.graph.cells) == 3

        # Action: Delete B, update A and C (C no longer depends on B)
        await k.sync_graph(
            cells={"0": "x = 10", "2": "z = x + 5"},
            run_ids=["0", "2"],
            delete_ids=["1"],
        )

        # Verify: B deleted, A and C updated
        assert len(k.graph.cells) == 2
        assert "0" in k.graph.cells
        assert "2" in k.graph.cells
        assert "1" not in k.graph.cells
        assert k.globals["x"] == 10
        assert "y" not in k.globals
        assert k.globals["z"] == 15

    async def test_sync_graph_error_propagation(
        self, any_kernel: Kernel
    ) -> None:
        """Test error propagation when sync introduces errors."""
        k = any_kernel
        # Setup: Cell 0 defines x
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x = 1"),
            ]
        )
        assert "x" in k.globals
        assert not k.errors

        # Action: Sync with new cell 1 that also defines x (multiple definition)
        # Running both cells to trigger the error in both
        await k.sync_graph(
            cells={"0": "x = 1", "1": "x = 2"},
            run_ids=["0", "1"],
            delete_ids=[],
        )

        # Verify: Multiple definition error in both cells
        assert "x" not in k.globals
        assert set(k.errors.keys()) == {"0", "1"}
        assert isinstance(k.errors["0"][0], MultipleDefinitionError)
        assert isinstance(k.errors["1"][0], MultipleDefinitionError)

    async def test_sync_graph_empty_sync(self, any_kernel: Kernel) -> None:
        """Test no-op sync when already in sync."""
        k = any_kernel
        # Setup: Create cells
        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="x = 1"),
                ExecuteCellCommand(cell_id="1", code="y = 2"),
            ]
        )
        assert k.globals["x"] == 1
        assert k.globals["y"] == 2

        # Action: Sync with same state (no changes)
        await k.sync_graph(
            cells={"0": "x = 1", "1": "y = 2"},
            run_ids=[],
            delete_ids=[],
        )

        # Verify: Nothing changed
        assert len(k.graph.cells) == 2
        assert k.globals["x"] == 1
        assert k.globals["y"] == 2
        assert not k.errors

    async def test_missing_module_detected(self, any_kernel: Kernel) -> None:
        k = any_kernel
        await k.run(
            [er := ExecuteCellCommand(cell_id="0", code="import foobar")]
        )
        cell = k.graph.cells[er.cell_id]
        assert cell.exception is not None
        assert isinstance(cell.exception, ModuleNotFoundError)
        assert cell.exception.name == "foobar"

        await k.run(
            [er := ExecuteCellCommand(cell_id="0", code="import marimo")]
        )
        cell = k.graph.cells[er.cell_id]
        assert cell.exception is None


class TestStrictExecution:
    @staticmethod
    async def test_cell_lambda(
        strict_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = strict_kernel
        await k.run(
            [
                exec_req.get("""Y = 1"""),
                exec_req.get(
                    """
                  _x = 1
                  X = 1
                  L = lambda x: x + _x + X + Y
                  """
                ),
                exec_req.get(
                    """
                V = L(1)
                V
                """
                ),
            ]
        )
        assert not k.errors
        assert "X" in k.globals
        assert "Y" in k.globals
        assert "L" in k.globals
        assert "V" in k.globals
        assert k.globals["V"] == 4

    @staticmethod
    async def test_cell_indirect_lambda(
        strict_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = strict_kernel
        await k.run(
            [
                exec_req.get("""Y = 1"""),
                exec_req.get(
                    """
                  _x = 1
                  X = 1
                  L = [lambda x: x + _x + X + Y]
                  """
                ),
                exec_req.get("V = L[0](1)"),
            ]
        )
        assert not k.errors
        assert "X" in k.globals
        assert "Y" in k.globals
        assert "L" in k.globals
        assert "V" in k.globals
        assert k.globals["V"] == 4

    @staticmethod
    async def test_cell_indirect_private(
        strict_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = strict_kernel
        await k.run(
            [
                exec_req.get(
                    """
                             Y = 1
                             _y = 1
                             def f(x):
                                return x + _y
                             """
                ),
                exec_req.get(
                    """
                  _x = 1
                  X = 1
                  L = [lambda x: f(x + _x + X + Y)]
                  """
                ),
                exec_req.get("V = L[0](1)"),
            ]
        )
        assert not k.errors
        assert "X" in k.globals
        assert "Y" in k.globals
        assert "L" in k.globals
        assert "V" in k.globals
        assert "f" in k.globals
        assert k.globals["V"] == 5

    @staticmethod
    async def test_cell_copy_works(
        strict_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = strict_kernel
        await k.run(
            [
                exec_req.get(
                    """
                             class namespace:
                                ...
                             X = namespace()
                             X.count = 1
                             """
                ),
                exec_req.get(
                    """
                  X.count += 1
                  V0 = X.count
                  """
                ),
                exec_req.get(
                    """
                  X.count += 10
                  V1 = X.count
                  """
                ),
            ]
        )
        assert not k.errors
        assert "X" in k.globals
        assert "V0" in k.globals
        assert "V1" in k.globals
        assert k.globals["X"].count == 1
        assert k.globals["V0"] == 2
        assert k.globals["V1"] == 11

    @staticmethod
    @pytest.mark.xfail(
        sys.version_info >= (3, 13),
        reason="Namespace handling changes in Python 3.13",
    )
    async def test_cell_zero_copy_works(
        strict_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = strict_kernel
        await k.run(
            [
                exec_req.get(
                    """
                             import marimo as mo
                             class namespace:
                                ...
                             X = namespace()
                             X.count = 1
                             X = mo._runtime.copy.zero_copy(X)
                             """
                ),
                exec_req.get(
                    """
                  mo._runtime.copy.unwrap_copy(X).count += 1
                  V0 = X.count
                  """
                ),
                exec_req.get(
                    """
                  mo._runtime.copy.unwrap_copy(X).count += 10
                  V1 = X.count
                  """
                ),
            ]
        )
        assert not k.errors
        assert "X" in k.globals
        assert "V0" in k.globals
        assert "V1" in k.globals
        assert k.globals["X"].count == 12
        assert k.globals["V0"] in (2, 12)
        if k.globals["V0"] == 2:
            assert k.globals["V1"] == 12
        else:
            assert k.globals["V1"] == 11

    @staticmethod
    async def test_wont_execute_bad_ref(execution_kernel: Kernel) -> None:
        k = execution_kernel
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code=textwrap.dedent(
                        """
                    try:
                        missing
                    except:
                        pass
                    x = 1
                    """
                    ),
                ),
            ]
        )

        if k.execution_type == "strict":
            assert "x" not in k.globals
            assert set(k.errors.keys()) == {"0"}
            assert len(k.errors["0"]) == 1
            assert isinstance(k.errors["0"][0], MarimoStrictExecutionError)
            assert k.errors["0"][0].ref == "missing"
        # Check that normal execution still runs the block
        else:
            assert "x" in k.globals
            assert not k.errors

    @staticmethod
    async def test_runtime_failure(strict_kernel: Kernel) -> None:
        k = strict_kernel
        # We keep variable data for reassignments, so static analysis should
        # succeed
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code=textwrap.dedent(
                        """
                    X = 1
                    Y = 2
                    l = lambda x: x + X
                    L = l
                    l = lambda x: x + Y
                    """
                    ),
                ),
                ExecuteCellCommand(
                    cell_id="1",
                    code=textwrap.dedent(
                        """
                    x = L(1)
                    """
                    ),
                ),
            ]
        )
        assert "x" in k.globals
        assert k.globals["x"] == 2

    @staticmethod
    async def test_runtime_resolution_private(
        strict_kernel: Kernel,
    ) -> None:
        k = strict_kernel
        # We keep variable data for reassignments, so static analysis should
        # succeed
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code=textwrap.dedent(
                        """
                    _X = 1
                    Y = 2
                    l = lambda x: x + _X
                    L = l
                    l = lambda x: x + Y
                    """
                    ),
                ),
                ExecuteCellCommand(
                    cell_id="1",
                    code=textwrap.dedent(
                        """
                    x = L(1)
                    """
                    ),
                ),
            ]
        )
        assert "x" in k.globals
        assert k.globals["x"] == 2


class TestImports:
    async def test_import_triggers_execution(
        self, k: Kernel, exec_req: ExecReqProvider
    ) -> None:
        await k.run([exec_req.get("random; x = 0")])
        assert "x" not in k.globals

        await k.run([exec_req.get("import random")])
        assert k.globals["x"] == 0

    async def test_reimport_doesnt_trigger_execution(
        self, k: Kernel, exec_req: ExecReqProvider
    ) -> None:
        await k.run([er := exec_req.get("import random")])

        await k.run([exec_req.get("x = random.randint(0, 100000)")])
        x = k.globals["x"]

        # re-running an import shouldn't retrigger execution
        await k.run([er])
        assert k.globals["x"] == x

    async def test_incremental_import_doesnt_trigger_execution(
        self, k: Kernel, exec_req: ExecReqProvider
    ) -> None:
        await k.run([er := exec_req.get("import random")])

        await k.run([exec_req.get("x = random.randint(0, 100000)")])
        x = k.globals["x"]

        # adding another import to the cell shouldn't rerun dependents
        # of already imported modules
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id=er.cell_id, code="import random; import time"
                )
            ]
        )
        assert k.globals["x"] == x

    async def test_transition_out_of_error_triggers_run(
        self, k: Kernel, exec_req: ExecReqProvider
    ) -> None:
        await k.run(
            [
                exec_req.get("import random"),
                er := exec_req.get("import random"),
                exec_req.get("random; x = 0"),
            ]
        )
        assert "x" not in k.globals

        await k.delete_cell(DeleteCellCommand(cell_id=er.cell_id))
        assert "x" in k.globals

    async def test_different_import_same_def(
        self, k: Kernel, exec_req: ExecReqProvider
    ) -> None:
        await k.run([er := exec_req.get("import random")])

        await k.run([exec_req.get("x = random.randint(0, 100000)")])
        assert "x" in k.globals

        # er.cell_id is still an import block, still defines random,
        # but brings random from another place; descendant should run
        await k.run(
            [ExecuteCellCommand(er.cell_id, code="from random import random")]
        )
        assert "random" in k.globals
        # randint is on toplevel random, not random.random
        assert "x" not in k.globals

    async def test_after_import_error(
        self, k: Kernel, exec_req: ExecReqProvider
    ) -> None:
        await k.run(
            [
                er := exec_req.get("import time; import fake_module"),
                exec_req.get("time; x = 1"),
            ]
        )
        assert "x" not in k.globals

        await k.run([ExecuteCellCommand(er.cell_id, code="import time")])
        assert k.globals["x"] == 1


class TestStoredOutput:
    async def test_ui_element_in_output_stored(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel

        await k.run(
            [
                er := exec_req.get(
                    """
                    import marimo as mo

                    mo.ui.checkbox()
                    """
                )
            ]
        )
        cell = k.graph.cells[er.cell_id]
        assert isinstance(cell.output, UIElement)

    async def test_ui_element_in_nested_output_stored(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel

        await k.run(
            [
                er := exec_req.get(
                    """
                    import marimo as mo

                    [mo.ui.checkbox()]
                    """
                )
            ]
        )
        cell = k.graph.cells[er.cell_id]
        assert isinstance(cell.output[0], UIElement)

    async def test_non_ui_elements_not_stored(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel

        await k.run(
            [
                er := exec_req.get(
                    """
                    import marimo as mo

                    'an output'
                    """
                )
            ]
        )
        cell = k.graph.cells[er.cell_id]
        assert cell.output is None

    async def test_cell_output_cleared_on_rerun(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel

        await k.run(
            [
                er := exec_req.get(
                    """
                    import marimo as mo

                    mo.ui.checkbox()
                    """
                )
            ]
        )
        cell = k.graph.cells[er.cell_id]
        assert isinstance(cell.output, UIElement)

        await k.run(
            [
                exec_req.get_with_id(
                    er.cell_id,
                    """
                    import marimo as mo

                    raise ValueError
                    """,
                )
            ]
        )
        cell = k.graph.cells[er.cell_id]
        assert cell.output is None

    async def test_formatter_import_error_handled(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        """Test that ImportError in formatter is handled gracefully.

        When a formatter (like _repr_html_) raises an ImportError, the cell
        should still execute successfully, but the exception should be stored
        in runner.exceptions for the missing_packages_hook to detect.
        """
        k = mocked_kernel.k
        assert k.packages_callbacks.package_manager is not None

        await k.run(
            [
                er := exec_req.get(
                    """
                    class CustomObject:
                        def _repr_html_(self):
                            import missing_package

                    obj = CustomObject()
                    obj
                    """
                )
            ]
        )

        # Cell should execute successfully (exception is in formatter, not execution)
        cell = k.graph.cells[er.cell_id]
        assert cell.exception is None
        assert "obj" in k.globals
        assert "CustomObject" in k.globals

        # Check that the output was still broadcast (even if formatting failed)
        stream = MockStream(mocked_kernel.stream)
        cell_notifications = stream.cell_notifications
        output_ops = [op for op in cell_notifications if op.output is not None]
        # Should have output, even if formatter failed (falls back to plain formatter)
        assert len(output_ops) > 0
        op_names = [op.get("op") for op in stream.operations]
        assert "missing-package-alert" in op_names

    async def test_formatter_module_not_found_error_handled(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        """Test that ModuleNotFoundError in formatter is handled gracefully.

        When a formatter (like _repr_html_) raises a ModuleNotFoundError, the cell
        should still execute successfully, but the exception should be stored
        in runner.exceptions for the missing_packages_hook to detect.
        """
        k = mocked_kernel.k
        assert k.packages_callbacks.package_manager is not None

        await k.run(
            [
                er := exec_req.get(
                    """
                    class CustomObject:
                        def _repr_html_(self):
                            raise ModuleNotFoundError("another_missing_package", name="another_missing_package")

                    obj = CustomObject()
                    obj
                    """
                )
            ]
        )

        # Cell should execute successfully (exception is in formatter, not execution)
        cell = k.graph.cells[er.cell_id]
        assert cell.exception is None
        assert "obj" in k.globals
        assert "CustomObject" in k.globals

        # Check that the output was still broadcast (even if formatting failed)
        stream = MockStream(mocked_kernel.stream)
        cell_notifications = stream.cell_notifications
        output_ops = [op for op in cell_notifications if op.output is not None]
        # Should have output, even if formatter failed (falls back to plain formatter)
        assert len(output_ops) > 0
        op_names = [op.get("op") for op in stream.operations]
        assert "missing-package-alert" in op_names

    async def test_marimo_submodule_not_reported_as_missing(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        """A failed `import marimo.<x>` must not raise a missing-package alert.

        marimo is always installed; a missing submodule can't be fixed by
        installing marimo, so we never nudge callers (e.g. code_mode) to
        install it.
        """
        k = mocked_kernel.k
        assert k.packages_callbacks.package_manager is not None

        await k.run(
            [
                exec_req.get("import marimo.this_submodule_does_not_exist"),
            ]
        )

        stream = MockStream(mocked_kernel.stream)
        op_names = [op.get("op") for op in stream.operations]
        assert "missing-package-alert" not in op_names


class TestDisable:
    async def test_disable_and_reenable_not_stale(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        graph = k.graph
        await k.run(
            [
                exec_req.get(
                    """
                        import weakref
                        class namespace:
                            ...
                        ns = namespace()
                        ns.count = 0
                        ref = weakref.ref(ns)
                        """
                ),
                er_2 := exec_req.get("ref().count += 1"),
            ]
        )
        assert k.globals["ns"].count == 1
        assert not graph.get_stale()

        # disable and re-enable cell 2: cell 2 should not re-run because it
        # shouldn't have passed through stale status
        # disable cell 2
        await k.set_cell_config(
            UpdateCellConfigCommand(configs={er_2.cell_id: {"disabled": True}})
        )
        assert k.globals["ns"].count == 1
        assert not graph.get_stale()

        # re-enable cell 2
        await k.set_cell_config(
            UpdateCellConfigCommand(
                configs={er_2.cell_id: {"disabled": False}}
            )
        )
        # cell 2 should **not** have re-run
        assert k.globals["ns"].count == 1
        assert not graph.get_stale()

    async def test_disable_and_reenable_stale(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        graph = k.graph
        await k.run(
            [
                er_1 := exec_req.get(
                    """
                        class namespace:
                            ...
                        ns = namespace()
                        ns.count = 0
                        import weakref
                        ref = weakref.ref(ns)
                        """
                ),
                er_2 := exec_req.get("ref().count += 1"),
            ]
        )
        assert k.globals["ns"].count == 1
        assert not graph.get_stale()

        # disable and re-enable cell 2, making it stale in between;
        # cell 2 should re-run on enable
        await k.set_cell_config(
            UpdateCellConfigCommand(configs={er_2.cell_id: {"disabled": True}})
        )
        await k.run(
            [
                exec_req.get_with_id(
                    er_1.cell_id,
                    """
                    class namespace:
                        ...
                    ns = namespace()
                    ns.count = 10
                    import weakref
                    ref = weakref.ref(ns)
                    """,
                )
            ]
        )

        assert k.globals["ns"].count == 10
        assert k.graph.get_stale() == {er_2.cell_id}

        # re-enable cell 2
        await k.set_cell_config(
            UpdateCellConfigCommand(
                configs={er_2.cell_id: {"disabled": False}}
            )
        )
        if k.lazy():
            assert k.graph.get_stale() == {er_2.cell_id}
            await k.run([er_2])
        assert not k.graph.get_stale()
        # cell 2 should have re-run
        assert k.globals["ns"].count == 11

    async def test_disable_and_reenable_tree(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        # x
        # x --> y
        # x, y --> z
        k = any_kernel
        graph = k.graph
        await k.run(
            [
                (er_1 := exec_req.get("x = 1")),
                (er_2 := exec_req.get("y = x + 1")),
                (er_3 := exec_req.get("z = x + y")),
                (er_4 := exec_req.get("zz = z + 1")),
                (er_5 := exec_req.get("zzz = x + 1")),
            ]
        )
        assert k.globals["x"] == 1
        assert k.globals["y"] == 2
        assert k.globals["z"] == 3
        assert k.globals["zz"] == 4
        assert k.globals["zzz"] == 2
        assert not graph.get_stale()

        # disable cell 2
        await k.set_cell_config(
            UpdateCellConfigCommand(configs={er_2.cell_id: {"disabled": True}})
        )

        await k.run([ExecuteCellCommand(cell_id=er_1.cell_id, code="x = 2")])
        assert k.globals["x"] == 2
        if k.lazy():
            assert graph.get_stale() == {
                er_2.cell_id,
                er_3.cell_id,
                er_4.cell_id,
                er_5.cell_id,
            }
            await k.run([er_5])
        assert graph.get_stale() == {er_2.cell_id, er_3.cell_id, er_4.cell_id}
        assert k.globals["zzz"] == 3

        # enable cell 2: should run stale cells as a side-effect
        await k.set_cell_config(
            UpdateCellConfigCommand(
                configs={er_2.cell_id: {"disabled": False}}
            )
        )
        assert k.globals["x"] == 2
        assert k.globals["zzz"] == 3
        if k.lazy():
            assert graph.get_stale() == {
                er_2.cell_id,
                er_3.cell_id,
                er_4.cell_id,
            }
            # runs er_3 and er_2, which are stale ancestors
            await k.run([er_4])
        # stale cells **should have** updated
        assert not graph.get_stale()
        assert k.globals["y"] == 3
        assert k.globals["z"] == 5
        assert k.globals["zz"] == 6

    async def test_disable_consecutive(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        graph = k.graph
        await k.run(
            [
                (er_1 := exec_req.get("x = 1")),
                (er_2 := exec_req.get("y = x + 1")),
            ]
        )
        assert k.globals["x"] == 1
        assert k.globals["y"] == 2
        assert not graph.get_stale()

        # disable both cells
        await k.set_cell_config(
            UpdateCellConfigCommand(configs={er_1.cell_id: {"disabled": True}})
        )
        await k.set_cell_config(
            UpdateCellConfigCommand(configs={er_2.cell_id: {"disabled": True}})
        )
        # update the code of cell 1 -- both cells stale
        await k.run([er_1 := exec_req.get_with_id(er_1.cell_id, "x = 2")])
        assert graph.get_stale() == {er_1.cell_id, er_2.cell_id}

        # enable cell 1, but 2 still disabled
        await k.set_cell_config(
            UpdateCellConfigCommand(
                configs={er_1.cell_id: {"disabled": False}}
            )
        )
        if k.lazy():
            assert graph.get_stale() == {er_1.cell_id, er_2.cell_id}
            await k.run([er_1])

        assert k.globals["x"] == 2
        assert graph.get_stale() == {er_2.cell_id}

        # enable cell 2
        await k.set_cell_config(
            UpdateCellConfigCommand(
                configs={er_2.cell_id: {"disabled": False}}
            )
        )
        if k.lazy():
            assert graph.get_stale() == {er_2.cell_id}
            await k.run([er_2])

        assert not graph.get_stale()
        assert k.globals["x"] == 2
        assert k.globals["y"] == 3

    async def test_disable_syntax_error(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        graph = k.graph
        await k.run(
            [
                er_1 := exec_req.get("x = 1"),
            ]
        )
        assert k.globals["x"] == 1

        # disable cell
        await k.set_cell_config(
            UpdateCellConfigCommand(configs={er_1.cell_id: {"disabled": True}})
        )

        # add a syntax error
        await k.run([exec_req.get_with_id(er_1.cell_id, "x 2")])
        assert "x" not in k.globals

        # repair syntax, cell should still be disabled
        await k.run([er_1 := exec_req.get_with_id(er_1.cell_id, "x = 2")])
        assert "x" not in k.globals
        assert graph.cells[er_1.cell_id].stale

        # enable: should run
        await k.set_cell_config(
            UpdateCellConfigCommand(
                configs={er_1.cell_id: {"disabled": False}}
            )
        )
        if k.lazy():
            assert graph.cells[er_1.cell_id].stale
            await k.run([er_1])

        assert not graph.cells[er_1.cell_id].stale
        assert k.globals["x"] == 2

    async def test_disable_cycle(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run(
            [
                (er_1 := exec_req.get("a = b")),
                (er_2 := exec_req.get("b = a")),
            ]
        )
        await k.set_cell_config(
            UpdateCellConfigCommand(configs={er_1.cell_id: {"disabled": True}})
        )
        assert k.graph.cells[er_1.cell_id].config.disabled
        assert k.graph.cells[er_2.cell_id].disabled_transitively

        await k.set_cell_config(
            UpdateCellConfigCommand(configs={er_2.cell_id: {"disabled": True}})
        )
        await k.set_cell_config(
            UpdateCellConfigCommand(
                configs={er_1.cell_id: {"disabled": False}}
            )
        )
        assert k.graph.cells[er_1.cell_id].disabled_transitively
        assert k.graph.cells[er_2.cell_id].config.disabled

        # adding a new cell shouldn't toggle disabled states of either
        await k.run([exec_req.get("c = 0")])
        assert k.graph.cells[er_1.cell_id].disabled_transitively
        assert k.graph.cells[er_2.cell_id].config.disabled

        # breaking the cycle should re-enable
        await k.run([ExecuteCellCommand(cell_id=er_1.cell_id, code="a = 0")])

        assert not k.graph.cells[er_1.cell_id].stale
        assert not k.graph.cells[er_1.cell_id].disabled_transitively
        assert not k.graph.cells[er_1.cell_id].config.disabled

        assert k.graph.cells[er_2.cell_id].config.disabled
        assert k.graph.cells[er_2.cell_id].stale

    async def test_disable_cycle_incremental(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run([er_1 := exec_req.get("a = b")])
        await k.set_cell_config(
            UpdateCellConfigCommand(configs={er_1.cell_id: {"disabled": True}})
        )
        assert k.graph.cells[er_1.cell_id].config.disabled

        await k.run([er_2 := exec_req.get("b = a")])
        assert k.graph.cells[er_2.cell_id].disabled_transitively

    async def test_enable_cycle_incremental(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run(
            [
                (er_1 := exec_req.get("a = b")),
                (er_2 := exec_req.get("b = a")),
            ]
        )
        await k.set_cell_config(
            UpdateCellConfigCommand(configs={er_1.cell_id: {"disabled": True}})
        )
        assert k.graph.cells[er_1.cell_id].config.disabled
        assert k.graph.cells[er_2.cell_id].disabled_transitively

        await k.set_cell_config(
            UpdateCellConfigCommand(
                configs={er_1.cell_id: {"disabled": False}}
            )
        )
        assert not k.graph.cells[er_1.cell_id].config.disabled
        assert not k.graph.cells[er_2.cell_id].disabled_transitively
        assert k.graph.cells[er_2.cell_id].runtime_state == "idle"

    async def test_partial_config_update_preserves_disabled(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        """Config updates are partial: omitted keys keep their value.

        Regression test: toggling `expand_output` on a disabled cell used to
        drop `disabled` from the cell's stored metadata, so the cell ran the
        next time it was registered.
        """
        k = any_kernel
        er_1 = exec_req.get("x = 0")
        await k.run([er_1])

        await k.set_cell_config(
            UpdateCellConfigCommand(configs={er_1.cell_id: {"disabled": True}})
        )
        await k.set_cell_config(
            UpdateCellConfigCommand(
                configs={er_1.cell_id: {"expand_output": True}}
            )
        )
        assert k.cell_metadata[er_1.cell_id].config.disabled
        assert k.cell_metadata[er_1.cell_id].config.expand_output

        # editing the cell's code re-registers it, restoring the stored config
        await k.run([exec_req.get_with_id(er_1.cell_id, "x = 1")])
        assert k.graph.cells[er_1.cell_id].config.disabled
        assert k.graph.cells[er_1.cell_id].config.expand_output
        assert "x" not in k.globals

    async def test_enable_many_cells_runs_all_stale_cells(
        self, any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        """Enabling several cells at once re-runs every stale one."""
        k = any_kernel
        await k.run(
            [
                er_1 := exec_req.get("x = 0"),
                er_2 := exec_req.get("y = 0"),
            ]
        )
        configs = {
            er_1.cell_id: {"disabled": True},
            er_2.cell_id: {"disabled": True},
        }
        await k.set_cell_config(UpdateCellConfigCommand(configs=configs))

        # make both cells stale while disabled
        await k.run(
            [
                er_1 := exec_req.get_with_id(er_1.cell_id, "x = 1"),
                er_2 := exec_req.get_with_id(er_2.cell_id, "y = 1"),
            ]
        )
        assert k.graph.get_stale() == {er_1.cell_id, er_2.cell_id}

        # re-enable both in a single request
        await k.set_cell_config(
            UpdateCellConfigCommand(
                configs={
                    er_1.cell_id: {"disabled": False},
                    er_2.cell_id: {"disabled": False},
                }
            )
        )
        if k.lazy():
            await k.run([er_1, er_2])
        assert k.globals["x"] == 1
        assert k.globals["y"] == 1
        assert not k.graph.get_stale()


class TestAsyncIO:
    @staticmethod
    async def test_toplevel_await_allowed(
        any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run(
            [
                exec_req.get(
                    """
                    import asyncio
                    await asyncio.sleep(0)
                    ran = True
                    """
                ),
            ]
        )
        assert k.globals["ran"]

    @staticmethod
    async def test_toplevel_gather(
        any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run(
            [
                exec_req.get(
                    """
                    l = []
                    async def f():
                        l.append(1)
                        await asyncio.sleep(0.1)
                        l.append(2)

                    import asyncio
                    await asyncio.gather(f(), f())
                    """
                ),
            ]
        )
        assert k.globals["l"] == [1, 1, 2, 2]

    @staticmethod
    async def test_wait_for(
        any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel

        await k.run(
            [
                exec_req.get(
                    """
                    import asyncio
                    async def eternity():
                        await asyncio.sleep(3600)

                    e = None
                    try:
                        await asyncio.wait_for(eternity(), timeout=0)
                    except asyncio.exceptions.TimeoutError as exc:
                        e = exc
                    """
                ),
            ]
        )
        assert not k.errors
        assert isinstance(k.globals["e"], asyncio.exceptions.TimeoutError)

    @staticmethod
    async def test_await_future(
        any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run(
            [
                exec_req.get(
                    """
                    import asyncio
                    future = asyncio.Future()
                    future.set_result(1)
                    """
                ),
                exec_req.get(
                    """
                    result = await future
                    """
                ),
            ]
        )
        assert k.globals["result"] == 1
        assert k.globals["future"].done()

    @staticmethod
    async def test_await_future_complex(
        any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run(
            [
                exec_req.get(
                    """
                    import asyncio
                    """
                ),
                exec_req.get(
                    """
                    async def set_after(fut, delay, value):
                        await asyncio.sleep(delay)
                        fut.set_result(value)
                    """
                ),
                exec_req.get(
                    """
                    fut = asyncio.Future()
                    asyncio.create_task(set_after(fut, 0.01, "done"))
                    result = await fut
                    """
                ),
            ]
        )
        assert k.globals["result"] == "done"

    @staticmethod
    async def test_run_in_default_executor(
        any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run(
            [
                exec_req.get(
                    """
                    import asyncio
                    """
                ),
                exec_req.get(
                    """
                    def blocking():
                        return "done"
                    """
                ),
                exec_req.get(
                    """
                    res = await asyncio.get_running_loop().run_in_executor(
                        None, blocking)
                    """
                ),
            ]
        )
        assert k.globals["res"] == "done"

    @staticmethod
    async def test_run_in_threadpool_executor(
        any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run(
            [
                exec_req.get(
                    """
                    import asyncio
                    import concurrent.futures
                    """
                ),
                exec_req.get(
                    """
                    def blocking():
                        return "done"
                    """
                ),
                exec_req.get(
                    """
                    loop = asyncio.get_running_loop()
                    with concurrent.futures.ThreadPoolExecutor() as pool:
                        res = await loop.run_in_executor(pool, blocking)
                    """
                ),
            ]
        )
        assert k.globals["res"] == "done"

    @staticmethod
    @pytest.mark.xfail(
        condition=sys.platform == "win32"
        or sys.platform == "darwin"
        or sys.version_info >= (3, 14),
        reason=(
            "Bug in interaction with multiprocessing on Windows, macOS; "
            "doesn't work in Jupyter either. Seems to have issue in 3.14 "
            "as well (pool doesn't copy vars from patched module correctly)."
        ),
    )
    async def test_run_in_processpool_executor(
        any_kernel: Kernel, exec_req: ExecReqProvider
    ) -> None:
        k = any_kernel
        await k.run(
            [
                exec_req.get(
                    """
                    import asyncio
                    import concurrent.futures
                    """
                ),
                exec_req.get(
                    """
                    def blocking():
                        return "done"
                    """
                ),
                exec_req.get(
                    """
                    loop = asyncio.get_running_loop()
                    with concurrent.futures.ProcessPoolExecutor() as pool:
                        res = await loop.run_in_executor(pool, blocking)
                    """
                ),
            ]
        )
        assert not k.errors
        assert not k.stderr.messages, k.stderr
        assert not k.stdout.messages, k.stdout
        assert k.globals["res"] == "done"


@pytest.mark.skipif(not HAS_SQL, reason="SQL deps not available")
class TestSQL:
    async def test_sql_table(self, k: Kernel) -> None:
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code="import marimo as mo",
                ),
                ExecuteCellCommand(
                    cell_id="1", code="df = mo.sql('SELECT * from t1')"
                ),
            ]
        )
        assert "df" not in k.globals

        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="2",
                    code="import polars as pl; t1_df = pl.from_dict({'a': [42]})",
                ),
                # cell 1 should automatically execute due to the definition of
                # t1
                ExecuteCellCommand(
                    cell_id="3",
                    code="mo.sql('CREATE OR REPLACE TABLE t1 as SELECT * FROM t1_df')",
                ),
            ]
        )

        # make sure cell 1 executed, defining df
        assert k.globals["t1_df"].to_dict(as_series=False) == {"a": [42]}

        await k.delete_cell(DeleteCellCommand(cell_id="3"))
        # t1 should be dropped since it's an in-memory table;
        # cell 1 should re-run but will fail to find t1
        assert "df" not in k.globals

    async def test_sql_table_with_duckdb(self, k: Kernel) -> None:
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code="import marimo as mo",
                ),
                ExecuteCellCommand(
                    cell_id="1", code="df = duckdb.sql('SELECT * from t1')"
                ),
            ]
        )
        assert "df" not in k.globals

        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="2",
                    code="import polars as pl; t1_df = pl.from_dict({'a': [42]})",
                ),
                # cell 1 should automatically execute due to the definition of
                # t1
                ExecuteCellCommand(
                    cell_id="3",
                    code="duckdb.sql('CREATE OR REPLACE TABLE t1 as SELECT * FROM t1_df')",
                ),
            ]
        )

        # make sure cell 1 executed, defining df
        assert k.globals["t1_df"].to_dict(as_series=False) == {"a": [42]}

        await k.delete_cell(DeleteCellCommand(cell_id="3"))
        # t1 should be dropped since it's an in-memory table;
        # cell 1 should re-run but will fail to find t1
        assert "df" not in k.globals

    async def test_sql_view(self, k: Kernel) -> None:
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code="import marimo as mo",
                ),
                ExecuteCellCommand(
                    cell_id="1", code="df = mo.sql('SELECT * from view')"
                ),
            ]
        )
        assert "df" not in k.globals

        await k.run(
            [
                # cell 1 should automatically execute due to the definition of
                # t1
                ExecuteCellCommand(
                    cell_id="2",
                    code="mo.sql('CREATE OR REPLACE VIEW view as SELECT 42')",
                ),
            ]
        )

        assert not k.errors
        # make sure cell 1 executed, defining df
        assert "df" in k.globals

        await k.delete_cell(DeleteCellCommand(cell_id="2"))
        # view should be dropped since it's an in-memory table;
        # cell 1 should re-run but will fail to find t1
        assert "df" not in k.globals

    async def test_sql_secure_view(self, k: Kernel) -> None:
        import duckdb

        from marimo._sql.utils import is_duckdb_v2

        if not is_duckdb_v2():
            pytest.skip("Secure views require DuckDB 2")

        await k.run(
            [
                ExecuteCellCommand(cell_id="0", code="import marimo as mo"),
                ExecuteCellCommand(
                    cell_id="1",
                    code="df = mo.sql('SELECT * FROM secure_view', output=False)",
                ),
                ExecuteCellCommand(
                    cell_id="2",
                    code="mo.sql('CREATE SECURE VIEW secure_view AS SELECT * FROM source_table', output=False)",
                ),
                ExecuteCellCommand(
                    cell_id="3",
                    code="mo.sql('CREATE TABLE source_table AS SELECT 42 AS value', output=False)",
                ),
            ]
        )
        assert not k.errors
        assert k.globals["df"].to_dict(as_series=False) == {"value": [42]}

        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="3",
                    code="mo.sql('CREATE TABLE source_table AS SELECT 43 AS value', output=False)",
                )
            ]
        )
        assert not k.errors
        assert k.globals["df"].to_dict(as_series=False) == {"value": [43]}

        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="2",
                    code="mo.sql('CREATE OR REPLACE SECURE VIEW secure_view AS SELECT value * 2 AS value FROM source_table', output=False)",
                )
            ]
        )
        assert not k.errors
        assert k.globals["df"].to_dict(as_series=False) == {"value": [86]}

        await k.delete_cell(DeleteCellCommand(cell_id="2"))
        assert "df" not in k.globals
        assert (
            duckdb.sql(
                "SELECT view_name FROM duckdb_views() WHERE view_name = 'secure_view'"
            ).fetchall()
            == []
        )

    @pytest.mark.parametrize(
        ("catalog", "schema"),
        [
            (None, None),
            (None, "main"),
            (None, "custom-schema"),
            ("memory", "main"),
            ("memory", "custom-schema"),
            # A schema containing a literal "." must not be confused with
            # a catalog/schema separator when resolving the qualified name
            # to drop.
            (None, "my.schema"),
        ],
        ids=[
            "unqualified",
            "explicit-schema",
            "custom-schema",
            "explicit-catalog-and-schema",
            "explicit-catalog-and-custom-schema",
            "dotted-schema",
        ],
    )
    async def test_sql_table_with_special_char_name_is_dropped(
        self, k: Kernel, catalog: str | None, schema: str | None
    ) -> None:
        # Regression test for #10338: an in-memory table whose name needs
        # quoting (e.g. a hyphen) must still be cleaned up.
        import duckdb

        resolved_schema = schema or "main"
        if resolved_schema != "main":
            duckdb.execute(f'CREATE SCHEMA IF NOT EXISTS "{resolved_schema}"')

        def table_exists() -> bool:
            row = duckdb.execute(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_catalog = 'memory' AND table_schema = ? "
                "AND table_name = 'manual-holdings'",
                [resolved_schema],
            ).fetchall()[0]
            assert row is not None
            return bool(row[0] > 0)

        qualified_name = ".".join(
            f'"{part}"'
            for part in (catalog, schema, "manual-holdings")
            if part
        )

        try:
            await k.run(
                [
                    ExecuteCellCommand(
                        cell_id=CellId_t("0"), code="import marimo as mo"
                    ),
                    ExecuteCellCommand(
                        cell_id=CellId_t("1"),
                        code=(
                            "mo.sql('CREATE OR REPLACE TABLE "
                            f"{qualified_name} AS SELECT 1 AS a')"
                        ),
                    ),
                ]
            )
            assert not k.errors
            assert table_exists()

            # Deleting the defining cell triggers cleanup of the in-memory
            # table.
            await k.delete_cell(DeleteCellCommand(cell_id=CellId_t("1")))
            assert not table_exists()
        finally:
            if resolved_schema != "main":
                duckdb.execute(
                    f'DROP SCHEMA IF EXISTS memory."{resolved_schema}" CASCADE'
                )

    async def test_sql_table_on_attached_catalog_is_not_dropped(
        self, k: Kernel
    ) -> None:
        """
        `CREATE TABLE <catalog>.<table>` is shorthand for
        `<catalog>.main.<table>`, which is ambiguous with `<schema>.<table>`
        in the default "memory" catalog. Cleanup must resolve this against
        the real attached catalogs, so it neither leaves the attached
        table undropped-but-mistaken-for-memory, nor drops an unrelated,
        same-named table living in a "memory" schema of the same name.
        """
        import duckdb

        duckdb.execute("ATTACH ':memory:' AS other_db")
        try:

            def attached_table_exists() -> bool:
                row = duckdb.execute(
                    """
                    SELECT count(*) FROM information_schema.tables
                    WHERE table_catalog = 'other_db'
                    AND table_schema = 'main'
                    AND table_name = 'holdings'
                    """
                ).fetchall()[0]
                assert row is not None
                return bool(row[0] > 0)

            def memory_schema_table_exists() -> bool:
                row = duckdb.execute(
                    """
                    SELECT count(*) FROM information_schema.tables
                    WHERE table_catalog = 'memory'
                    AND table_schema = 'other_db'
                    AND table_name = 'holdings'
                    """
                ).fetchall()[0]
                assert row is not None
                return bool(row[0] > 0)

            await k.run(
                [
                    ExecuteCellCommand(
                        cell_id=CellId_t("0"), code="import marimo as mo"
                    ),
                    ExecuteCellCommand(
                        cell_id=CellId_t("1"),
                        code=(
                            "mo.sql('CREATE OR REPLACE TABLE other_db.holdings "
                            "AS SELECT 1 AS a')"
                        ),
                    ),
                ]
            )
            assert not k.errors
            assert attached_table_exists()

            # An unrelated table happens to be created afterwards in a
            # "memory" schema with the same name as the attached catalog.
            # Cleanup must not confuse the two.
            duckdb.execute('CREATE SCHEMA IF NOT EXISTS "other_db"')
            duckdb.execute(
                'CREATE TABLE memory."other_db".holdings AS SELECT 2 AS a'
            )

            # Deleting the defining cell must not drop the attached table,
            # and must not touch the unrelated table in memory."other_db".
            await k.delete_cell(DeleteCellCommand(cell_id=CellId_t("1")))
            assert attached_table_exists()
            assert memory_schema_table_exists()
        finally:
            duckdb.execute("DETACH other_db")
            duckdb.execute('DROP SCHEMA IF EXISTS memory."other_db" CASCADE')

    async def test_sql_table_qualified_with_default_catalog_is_dropped(
        self, k: Kernel
    ) -> None:
        # `CREATE TABLE memory.holdings ...` is a two-part
        # name whose qualifier happens to be "memory", the default catalog's
        # own name. DuckDB resolves this to `memory.main.holdings`, not a
        # schema literally named "memory"; cleanup must match.
        import duckdb

        def table_exists() -> bool:
            row = duckdb.execute(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_catalog = 'memory' AND table_schema = 'main' "
                "AND table_name = 'holdings'"
            ).fetchall()[0]
            assert row is not None
            return bool(row[0] > 0)

        await k.run(
            [
                ExecuteCellCommand(
                    cell_id=CellId_t("0"), code="import marimo as mo"
                ),
                ExecuteCellCommand(
                    cell_id=CellId_t("1"),
                    code=(
                        "mo.sql('CREATE OR REPLACE TABLE memory.holdings "
                        "AS SELECT 1 AS a')"
                    ),
                ),
            ]
        )
        assert not k.errors
        assert table_exists()

        await k.delete_cell(DeleteCellCommand(cell_id=CellId_t("1")))
        assert not table_exists()

    async def test_sql_query_as_local_df(self, k: Kernel) -> None:
        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="0",
                    code="import marimo as mo; import polars as pl",
                ),
                ExecuteCellCommand(
                    cell_id="1",
                    code="source_df = pl.DataFrame({'val': [42]})",
                ),
                ExecuteCellCommand(
                    cell_id="2",
                    code="df = mo.sql('SELECT * FROM source_df')",
                ),
            ]
        )
        assert not k.errors
        assert k.globals["df"].to_dict(as_series=False) == {"val": [42]}

        await k.run(
            [
                ExecuteCellCommand(
                    cell_id="3",
                    code="""
import duckdb
conn = duckdb.connect()""",
                ),
                ExecuteCellCommand(
                    cell_id="4",
                    code="df2 = mo.sql('SELECT * FROM source_df', engine=conn)",
                ),
            ]
        )
        assert not k.errors
        assert k.globals["df2"].to_dict(as_series=False) == {"val": [42]}


class TestStateTransitions:
    async def test_statuses_not_repeated_ok_run(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        k = mocked_kernel.k
        await k.run(
            [
                exec_req.get("x = 0"),
            ]
        )

        stream = MockStream(mocked_kernel.stream)
        cell_notifications = stream.cell_notifications

        n_queued = sum(1 for op in cell_notifications if op.status == "queued")
        assert n_queued == 1

        n_running = sum(
            1 for op in cell_notifications if op.status == "running"
        )
        assert n_running == 1

        n_idle = sum(1 for op in cell_notifications if op.status == "idle")
        assert n_idle == 1

    async def test_statuses_not_repeated_on_stop(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        k = mocked_kernel.k
        await k.run(
            [
                exec_req.get("import marimo as mo; mo.stop(True)"),
            ]
        )

        cell_notifications = mocked_kernel.stream.cell_notifications

        n_queued = sum(1 for op in cell_notifications if op.status == "queued")
        assert n_queued == 1

        n_running = sum(
            1 for op in cell_notifications if op.status == "running"
        )
        assert n_running == 1

        n_idle = sum(1 for op in cell_notifications if op.status == "idle")
        assert n_idle == 1

    async def test_statuses_not_repeated_on_interruption(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        k = mocked_kernel.k
        await k.run(
            [
                exec_req.get(
                    "from marimo._runtime.control_flow import MarimoInterrupt; raise MarimoInterrupt()"
                ),
            ]
        )

        stream = MockStream(mocked_kernel.stream)
        cell_notifications = stream.cell_notifications

        n_queued = sum(1 for op in cell_notifications if op.status == "queued")
        assert n_queued == 1

        n_running = sum(
            1 for op in cell_notifications if op.status == "running"
        )
        assert n_running == 1

        n_idle = sum(1 for op in cell_notifications if op.status == "idle")
        assert n_idle == 1

    async def test_statuses_not_repeated_on_exception(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        k = mocked_kernel.k
        await k.run(
            [
                exec_req.get("raise ValueError"),
            ]
        )

        stream = MockStream(mocked_kernel.stream)
        cell_notifications = stream.cell_notifications

        n_queued = sum(1 for op in cell_notifications if op.status == "queued")
        assert n_queued == 1

        n_running = sum(
            1 for op in cell_notifications if op.status == "running"
        )
        assert n_running == 1

        n_idle = sum(1 for op in cell_notifications if op.status == "idle")
        assert n_idle == 1

    async def test_descendant_status_reset_to_idle_on_error(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        k = mocked_kernel.k
        await k.run(
            [
                er_1 := exec_req.get("x = 0; raise ValueError"),
                er_2 := exec_req.get("x"),
            ]
        )

        stream = MockStream(mocked_kernel.stream)
        cell_notifications = stream.cell_notifications

        # er_1 and er_2
        n_queued = sum(1 for op in cell_notifications if op.status == "queued")
        assert n_queued == 2

        # only er_1 runs
        n_running = sum(
            1 for op in cell_notifications if op.status == "running"
        )
        assert n_running == 1

        # er_1 and er_2
        n_idle = sum(1 for op in cell_notifications if op.status == "idle")
        assert n_idle == 2

        assert k.graph.cells[er_1.cell_id].runtime_state == "idle"
        assert k.graph.cells[er_2.cell_id].runtime_state == "idle"

    async def test_descendant_status_reset_to_idle_on_interrupt(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        k = mocked_kernel.k
        await k.run(
            [
                er_1 := exec_req.get(
                    """
                    from marimo._runtime.control_flow import MarimoInterrupt

                    x = 0
                    raise MarimoInterrupt
                    """
                ),
                er_2 := exec_req.get("x"),
            ]
        )

        stream = MockStream(mocked_kernel.stream)
        cell_notifications = stream.cell_notifications

        # er_1 and er_2
        n_queued = sum(1 for op in cell_notifications if op.status == "queued")
        assert n_queued == 2

        # only er_1 runs
        n_running = sum(
            1 for op in cell_notifications if op.status == "running"
        )
        assert n_running == 1

        # er_1 and er_2
        n_idle = sum(1 for op in cell_notifications if op.status == "idle")
        assert n_idle == 2

        assert k.graph.cells[er_1.cell_id].runtime_state == "idle"
        assert k.graph.cells[er_2.cell_id].runtime_state == "idle"

    @staticmethod
    async def test_variables_broadcast_only_on_change(
        mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        k = mocked_kernel.k
        stream = mocked_kernel.stream

        # Initial run defines x
        er = exec_req.get("x = 1")
        await k.run([er])
        initial_messages = len(
            [
                m
                for m in stream.operations
                if isinstance(m, VariablesNotification)
            ]
        )
        assert initial_messages == 1

        # Re-running the same cell leaves declarations unchanged
        stream.messages.clear()
        await k.run([er])
        assert (
            sum(
                1
                for m in stream.operations
                if isinstance(m, VariablesNotification)
            )
            == 0
        )

        # Adding a new variable should broadcast Variables
        stream.messages.clear()
        er_2 = exec_req.get("y = 1")
        await k.run([er_2])
        assert (
            sum(
                1
                for m in stream.operations
                if isinstance(m, VariablesNotification)
            )
            == 1
        )

        # Adding a new edge should broadcast Variables
        stream.messages.clear()
        await k.run([exec_req.get("z = y")])
        assert (
            sum(
                1
                for m in stream.operations
                if isinstance(m, VariablesNotification)
            )
            == 1
        )

        # Modifying a value without changing edges/defs needs no broadcast
        stream.messages.clear()
        er_2.code = "y = 2"
        await k.run([exec_req.get_with_id(er_2.cell_id, er_2.code)])
        assert (
            sum(
                1
                for m in stream.operations
                if isinstance(m, VariablesNotification)
            )
            == 0
        )

        # Deleting a cell should broadcast Variables
        stream.messages.clear()
        await k.delete_cell(DeleteCellCommand(cell_id=er_2.cell_id))
        assert (
            sum(
                1
                for m in stream.operations
                if isinstance(m, VariablesNotification)
            )
            == 1
        )

    @staticmethod
    async def test_variables_empty_and_reordered(
        mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        k = mocked_kernel.k
        stream = mocked_kernel.stream

        def declarations() -> list[VariablesNotification]:
            return [
                m
                for m in stream.operations
                if isinstance(m, VariablesNotification)
            ]

        er = exec_req.get("pass")
        await k.run([er])
        assert declarations() == [VariablesNotification(variables=[])]
        stream.messages.clear()
        await k.run([er])
        assert declarations() == []

        await k.run([exec_req.get_with_id(er.cell_id, "z = 1\na = 2")])
        assert [v.name for v in declarations()[0].variables] == ["a", "z"]
        stream.messages.clear()
        await k.run([exec_req.get_with_id(er.cell_id, "a = 3\nz = 4")])
        assert declarations() == []

        await k.delete_cell(DeleteCellCommand(cell_id=er.cell_id))
        assert declarations() == [VariablesNotification(variables=[])]

    @staticmethod
    async def test_variables_broadcast_on_usage_change(
        mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        """Test that changing which variables a cell uses triggers a broadcast.

        This captures the bug where editing a cell to use fewer variables
        from an imported module wouldn't update the frontend's dependency info.
        """
        k = mocked_kernel.k
        stream = MockStream(mocked_kernel.stream)

        # Cell 1: Define multiple variables
        await k.run([exec_req.get("a = 1\nb = 2")])
        stream.messages.clear()

        # Cell 2: Use both variables
        er_2 = exec_req.get("print(a)\nprint(b)")
        await k.run([er_2])
        variables_msg_count = sum(
            1 for m in stream.operations if m["op"] == "variables"
        )
        assert variables_msg_count == 1

        # Check that both a and b show cell 2 in their used_by
        variables_msg = next(
            m for m in stream.operations if m["op"] == "variables"
        )
        variables = variables_msg["variables"]
        var_a = next(v for v in variables if v["name"] == "a")
        var_b = next(v for v in variables if v["name"] == "b")
        assert er_2.cell_id in var_a["used_by"]
        assert er_2.cell_id in var_b["used_by"]

        # Edit cell 2 to only use variable 'a'
        stream.messages.clear()
        await k.run([exec_req.get_with_id(er_2.cell_id, "print(a)")])

        # Should broadcast Variables because usage changed
        variables_msg_count = sum(
            1 for m in stream.operations if m["op"] == "variables"
        )
        assert variables_msg_count == 1

        # Check that only a shows cell 2 in used_by now
        variables_msg = next(
            m for m in stream.operations if m["op"] == "variables"
        )
        variables = variables_msg["variables"]
        var_a = next(v for v in variables if v["name"] == "a")
        var_b = next(v for v in variables if v["name"] == "b")
        assert er_2.cell_id in var_a["used_by"]
        assert er_2.cell_id not in var_b["used_by"]


class TestErrorHandling:
    @pytest.mark.parametrize(
        "code",
        [
            "raise ValueError('failed snapshot')",
            "x =",
            "from marimo._runtime.control_flow import MarimoInterrupt; raise MarimoInterrupt()",
        ],
    )
    async def test_error_captures_source_code(
        self,
        mocked_kernel: MockedKernel,
        exec_req: ExecReqProvider,
        code: str,
    ) -> None:
        request = exec_req.get(code)
        await mocked_kernel.k.run([request])
        error_op = _filter_to_error_ops(
            mocked_kernel.stream.cell_notifications
        )[0]
        assert error_op.output is not None
        assert error_op.output.code == code
        if code.startswith("raise ValueError"):
            error = _parse_error_output(error_op)[0]
            assert isinstance(error, MarimoExceptionRaisedError)
            assert error.traceback is not None
            assert "failed snapshot" in error.traceback

        await mocked_kernel.k.run(
            [ExecuteCellCommand(cell_id=request.cell_id, code="42")]
        )
        assert error_op.output.code == code

        newer_code = "raise ValueError('newer failure')"
        await mocked_kernel.k.run(
            [ExecuteCellCommand(cell_id=request.cell_id, code=newer_code)]
        )
        latest_error = _filter_to_error_ops(
            mocked_kernel.stream.cell_notifications
        )[-1]
        assert latest_error.output is not None
        assert latest_error.output.code == newer_code
        assert error_op.output.code == code

    async def test_cancelled_descendant_captures_own_code(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        await mocked_kernel.k.run(
            [
                exec_req.get("x = 0; raise ValueError('ancestor failure')"),
                child := exec_req.get("x + 1"),
            ]
        )
        error_ops = _filter_to_error_ops(
            mocked_kernel.stream.cell_notifications
        )
        child_op = next(op for op in error_ops if op.cell_id == child.cell_id)
        assert child_op.output is not None
        assert child_op.output.code == child.code
        assert child_op.console == []
        error = _parse_error_output(child_op)[0]
        assert isinstance(error, MarimoExceptionRaisedError)
        assert error.traceback is None
        assert error.raising_cell is not None

    async def test_error_handling(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        k = mocked_kernel.k
        await k.run([exec_req.get("raise ValueError('some secret error')")])
        cell_notifications = mocked_kernel.stream.cell_notifications
        error_cell_notification = _filter_to_error_ops(cell_notifications)
        assert len(error_cell_notification) == 1
        errors = _parse_error_output(error_cell_notification[0])

        assert len(errors) == 1
        assert isinstance(errors[0], MarimoExceptionRaisedError)
        assert errors[0].msg == "some secret error"
        assert errors[0].exception_type == "ValueError"

    @pytest.mark.parametrize(
        "kernel_fixture", ["mocked_kernel", "run_mode_kernel"]
    )
    async def test_error_from_non_iterable_eval_locals(
        self,
        kernel_fixture: str,
        request: pytest.FixtureRequest,
        exec_req: ExecReqProvider,
    ) -> None:
        # The same chain that patsy raises: a `NameError` from a mapping that
        # has no `__iter__`, re-raised as another error.
        mocked_kernel: MockedKernel = request.getfixturevalue(kernel_fixture)
        k = mocked_kernel.k
        k.user_config = copy.deepcopy(k.user_config)
        k.user_config.runtime.show_tracebacks = True
        await k.run(
            [
                exec_req.get(
                    """
                    class _Lookup:
                        def __getitem__(self, key):
                            raise KeyError(key)

                    try:
                        eval("missing", {}, _Lookup())
                    except NameError as _e:
                        raise ValueError("formula failed") from _e
                    """
                )
            ]
        )
        cell_notifications = mocked_kernel.stream.cell_notifications
        error_cell_notification = _filter_to_error_ops(cell_notifications)
        assert len(error_cell_notification) == 1
        errors = _parse_error_output(error_cell_notification[0])

        assert len(errors) == 1
        assert isinstance(errors[0], MarimoExceptionRaisedError)
        assert errors[0].msg == "formula failed"
        assert errors[0].exception_type == "ValueError"
        assert errors[0].traceback is not None
        assert "formula failed" in errors[0].traceback

    async def test_error_handling_in_run_mode(
        self, run_mode_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        k = run_mode_kernel.k
        await k.run([exec_req.get("raise ValueError('some secret error')")])
        cell_notifications = run_mode_kernel.stream.cell_notifications
        error_cell_notification = _filter_to_error_ops(cell_notifications)
        assert len(error_cell_notification) == 1
        errors = _parse_error_output(error_cell_notification[0])

        assert len(errors) == 1
        assert isinstance(errors[0], MarimoInternalError)
        assert errors[0].msg.startswith("An internal error occurred: ")
        assert error_cell_notification[0].output is not None
        assert error_cell_notification[0].output.code is msgspec.UNSET

        # Verify no traceback leaks via console output
        for op in cell_notifications:
            if op.console is not None:
                console_list = (
                    [op.console]
                    if not isinstance(op.console, list)
                    else op.console
                )
                for console_output in console_list:
                    assert "some secret error" not in str(
                        console_output.data
                    ), "Traceback leaked to console in run mode"

    @pytest.mark.parametrize(
        ("exception_type", "is_marimo_bug"),
        [("ValueError", False), ("MarimoBugError", True)],
    )
    async def test_error_handling_in_run_mode_with_show_tracebacks(
        self,
        run_mode_kernel: MockedKernel,
        exec_req: ExecReqProvider,
        exception_type: str,
        is_marimo_bug: bool,
    ) -> None:
        """When show_tracebacks is enabled, exceptions should not be
        sanitized and should include a formatted traceback."""
        k = run_mode_kernel.k
        k.user_config = copy.deepcopy(k.user_config)
        k.user_config.runtime.show_tracebacks = True
        await k.run(
            [
                exec_req.get(
                    "from marimo._core.errors import MarimoBugError\n"
                    f"raise {exception_type}('some secret error')"
                )
            ]
        )
        cell_notifications = run_mode_kernel.stream.cell_notifications
        error_cell_notification = _filter_to_error_ops(cell_notifications)
        assert len(error_cell_notification) == 1
        errors = _parse_error_output(error_cell_notification[0])

        assert len(errors) == 1
        assert isinstance(errors[0], MarimoExceptionRaisedError)
        assert errors[0].msg == "some secret error"
        assert errors[0].exception_type == exception_type
        assert errors[0].is_marimo_bug is is_marimo_bug
        assert errors[0].traceback is not None
        assert exception_type in errors[0].traceback

    async def test_name_error_includes_suggestion(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        """A NameError's "Did you mean: ..." suggestion should not be
        dropped from the error message (regression test)."""
        k = mocked_kernel.k
        await k.run(
            [
                exec_req.get("aaa = 1"),
                exec_req.get("print(aa)"),
            ]
        )
        cell_notifications = mocked_kernel.stream.cell_notifications
        error_cell_notification = _filter_to_error_ops(cell_notifications)
        assert len(error_cell_notification) == 1
        errors = _parse_error_output(error_cell_notification[0])

        assert len(errors) == 1
        assert isinstance(errors[0], MarimoExceptionRaisedError)
        assert errors[0].exception_type == "NameError"
        # The base message is stable across all supported Python versions.
        assert errors[0].msg.startswith("name 'aa' is not defined")
        # Python 3.13 was the first release where `TracebackException`
        # exposes the "Did you mean: ..." hint via `format_exception_only`,
        # which is what the runtime uses to build the message. On 3.10-3.12
        # the helper degrades to the base message; see test_tracebacks.py.
        if sys.version_info >= (3, 13):
            assert "Did you mean: 'aaa'?" in errors[0].msg

    async def test_name_error_private_import_hint(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        # MO-6804 / #10223: referencing another cell's underscore import
        # (`from ibis import _`) fails because such names are cell-local.
        # The bare Python NameError is misleading; marimo should explain
        # the privacy rule and suggest aliasing the import.
        k = mocked_kernel.k
        await k.run(
            [
                exec_req.get(
                    "import sys, types\n"
                    "_mod = types.ModuleType('fakelib')\n"
                    "_mod._ = 42\n"
                    "sys.modules['fakelib'] = _mod\n"
                    "ready = True"
                ),
                exec_req.get("ready\nfrom fakelib import _"),
                exec_req.get("res = _ + 1"),
            ]
        )
        assert "res" not in k.globals
        cell_notifications = mocked_kernel.stream.cell_notifications
        error_cell_notification = _filter_to_error_ops(cell_notifications)
        assert len(error_cell_notification) == 1
        errors = _parse_error_output(error_cell_notification[0])
        assert len(errors) == 1
        assert isinstance(errors[0], MarimoExceptionRaisedError)
        assert errors[0].exception_type == "NameError"
        assert "local to the cell" in errors[0].msg
        assert "`from fakelib import _ as lib`" in errors[0].msg
        # Blames the importing cell.
        assert errors[0].raising_cell is not None

    async def test_name_error_private_variable_hint(
        self, mocked_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        # Referencing another cell's private (underscore-prefixed)
        # variable produces a hint about the privacy rule rather than a
        # bare NameError with a mangled name.
        k = mocked_kernel.k
        await k.run(
            [
                exec_req.get("_x = 1"),
                exec_req.get("y = _x"),
            ]
        )
        assert "y" not in k.globals
        cell_notifications = mocked_kernel.stream.cell_notifications
        error_cell_notification = _filter_to_error_ops(cell_notifications)
        assert len(error_cell_notification) == 1
        errors = _parse_error_output(error_cell_notification[0])
        assert len(errors) == 1
        assert isinstance(errors[0], MarimoExceptionRaisedError)
        assert errors[0].exception_type == "NameError"
        # The message shows the name as written, not the mangled form.
        assert "Name `_x` is not defined" in errors[0].msg
        assert "remove the leading underscore" in errors[0].msg
        assert errors[0].raising_cell is not None

    async def test_error_handling_in_run_mode_stop(
        self, run_mode_kernel: MockedKernel, exec_req: ExecReqProvider
    ) -> None:
        k = run_mode_kernel.k
        await k.run(
            [
                exec_req.get("x = 10"),
                exec_req.get("x = 20"),
            ]
        )
        cell_notifications = run_mode_kernel.stream.cell_notifications
        error_cell_notification = _filter_to_error_ops(cell_notifications)
        assert len(error_cell_notification) == 2
        for op in error_cell_notification:
            errors = _parse_error_output(op)
            assert len(errors) == 1
            assert isinstance(errors[0], MarimoInternalError)
            assert errors[0].msg.startswith("An internal error occurred: ")


def test_notebook_dir_in_non_notebook_mode() -> None:
    assert notebook_dir() == pathlib.Path().absolute()
    assert notebook_location() == pathlib.Path().absolute()


async def test_future_annotations_not_inherited(
    k: Kernel, exec_req: ExecReqProvider
) -> None:
    await k.run(
        [
            exec_req.get(
                """
        class A: pass
        def foo() -> A:
            ...
        anno = foo.__annotations__
        """
            )
        ]
    )
    assert not k.errors
    assert k.globals["A"] == k.globals["anno"]["return"]


@pytest.mark.parametrize(
    "future_import",
    [
        "from __future__ import annotations",
        pytest.param(
            "",
            marks=pytest.mark.skipif(
                sys.version_info < (3, 14),
                reason="Annotations are deferred by default on Python 3.14+",
            ),
        ),
    ],
)
async def test_self_referential_function_annotation(
    any_kernel: Kernel, exec_req: ExecReqProvider, future_import: str
) -> None:
    k = any_kernel
    await k.run(
        [
            exec_req.get(
                f"""
                {future_import}
                def f(x: f) -> f:
                    return x
                result = f.__annotations__
                """
            )
        ]
    )
    assert not k.errors
    annotation = "f" if future_import else k.globals["f"]
    assert k.globals["result"] == {"x": annotation, "return": annotation}


@pytest.mark.parametrize("async_def", ["", "async "])
async def test_decorator_shadowed_by_parameter_reruns(
    k: Kernel, exec_req: ExecReqProvider, async_def: str
) -> None:
    await_expr = "await " if async_def else ""
    decorator = exec_req.get(
        f"""
        def dec(func):
            {async_def}def wrapped(*args):
                return ({await_expr}func(*args)) + 1
            return wrapped
        """
    )
    await k.run(
        [
            decorator,
            exec_req.get(
                f"""
                @dec
                {async_def}def f(dec):
                    return dec
                result = {await_expr}f(10)
                """
            ),
        ]
    )
    assert not k.errors
    assert k.globals["result"] == 11

    await k.run(
        [
            exec_req.get_with_id(
                decorator.cell_id, decorator.code.replace("+ 1", "+ 2")
            )
        ]
    )
    assert not k.errors
    assert k.globals["result"] == 12


@pytest.mark.parametrize("async_def", ["", "async "])
@pytest.mark.parametrize(
    ("signature", "annotation_name"),
    [
        ("(x: x)", "x"),
        ("(x: x, /)", "x"),
        ("(*, x: x)", "x"),
        ("(*x: x)", "x"),
        ("(**x: x)", "x"),
        ("(x) -> x", "return"),
    ],
)
async def test_annotation_shadowed_by_parameter_reruns(
    k: Kernel,
    exec_req: ExecReqProvider,
    async_def: str,
    signature: str,
    annotation_name: str,
) -> None:
    definition = exec_req.get("x = int")
    await k.run(
        [
            definition,
            exec_req.get(
                f"""
                {async_def}def f{signature}:
                    pass
                result = f.__annotations__
                """
            ),
        ]
    )
    assert not k.errors
    assert k.globals["result"] == {annotation_name: int}

    await k.run([exec_req.get_with_id(definition.cell_id, "x = str")])
    assert not k.errors
    assert k.globals["result"] == {annotation_name: str}


@pytest.mark.skipif(
    sys.version_info >= (3, 14),
    reason="These cases require eagerly evaluated annotations",
)
@pytest.mark.parametrize(
    "signature",
    [
        "(x: (y := int))",
        "() -> (y := int)",
        "(x: [(y := int) for _ in range(1)])",
        "(x: (lambda z=(y := int): z)())",
    ],
)
async def test_annotation_walrus_defines_dependency(
    k: Kernel, exec_req: ExecReqProvider, signature: str
) -> None:
    definition = exec_req.get(f"def f{signature}: pass")
    dependent = exec_req.get("result = y")
    await k.run([dependent, definition])
    assert not k.errors
    assert k.globals["result"] is int
    assert k.graph.cells[definition.cell_id].defs == {"f", "y"}
    assert k.graph.cells[dependent.cell_id].refs == {"y"}
    assert k.graph.parents[dependent.cell_id] == {definition.cell_id}
    assert not k.graph.cells[dependent.cell_id].stale
    k.graph.set_stale({definition.cell_id})
    assert k.graph.cells[dependent.cell_id].stale


@pytest.mark.skipif(
    sys.version_info < (3, 14),
    reason="Annotations are deferred by default on Python 3.14+",
)
@pytest.mark.parametrize(
    "annotation",
    [
        "[(y := int) for _ in (0,)]",
        "[[(y := int) for _ in (0,)] for _ in (0,)]",
    ],
)
async def test_deferred_annotation_walrus_defines_dependency(
    k: Kernel, exec_req: ExecReqProvider, annotation: str
) -> None:
    code = f"def f(x: {annotation}): pass"
    native_globals: dict[str, object] = {}
    exec(compile(code, "<native>", "exec", dont_inherit=True), native_globals)
    assert "y" not in native_globals
    exec("f.__annotations__", native_globals)
    assert native_globals["y"] is int

    definition = exec_req.get(code + "\nf.__annotations__")
    dependent = exec_req.get("result = y")
    await k.run([dependent, definition])
    assert not k.errors
    assert k.globals["result"] is int
    assert k.graph.cells[definition.cell_id].defs == {"f", "y"}
    assert k.graph.cells[dependent.cell_id].refs == {"y"}
    assert k.graph.parents[dependent.cell_id] == {definition.cell_id}
    assert not k.graph.cells[dependent.cell_id].stale
    k.graph.set_stale({definition.cell_id})
    assert k.graph.cells[dependent.cell_id].stale


@pytest.mark.skipif(
    sys.version_info >= (3, 14),
    reason="Python 3.14 disallows direct assignment expressions in annotations",
)
@pytest.mark.parametrize(
    "code",
    [
        "def f(x: (_y := int)): pass\nresult = _y",
        (
            "def outer():\n"
            "    def f(x: (y := int)): pass\n"
            "    return y\n"
            "result = outer()"
        ),
        (
            "class C:\n"
            "    def f(self, x: (y := int)): pass\n"
            "    seen = y\n"
            "result = C.seen"
        ),
    ],
    ids=["cell-local", "function", "class"],
)
async def test_annotation_walrus_respects_enclosing_scope(
    k: Kernel, exec_req: ExecReqProvider, code: str
) -> None:
    native_globals: dict[str, object] = {}
    exec(compile(code, "<native>", "exec", dont_inherit=True), native_globals)
    definition = exec_req.get(code)
    await k.run([definition])
    assert not k.errors
    assert k.globals["result"] is native_globals["result"] is int
    assert k.graph.cells[definition.cell_id].refs == {"int"}


async def test_annotation_walrus_in_lambda_stays_local(
    k: Kernel, exec_req: ExecReqProvider
) -> None:
    definition = exec_req.get("y = int")
    dependent = exec_req.get(
        "def f(x: (lambda: (y := str))()): pass\n"
        "annotation = f.__annotations__['x']\n"
        "result = y"
    )
    await k.run([dependent, definition])
    assert not k.errors
    assert k.globals["result"] is int
    assert k.globals["annotation"] is str
    assert k.graph.cells[dependent.cell_id].defs == {
        "f",
        "annotation",
        "result",
    }
    assert k.graph.cells[dependent.cell_id].refs == {"str", "y"}
    assert k.graph.parents[dependent.cell_id] == {definition.cell_id}


class TestMarkdownHandling:
    """Test markdown cell handling during kernel instantiation."""

    async def test_markdown_output_during_startup_compilation(
        self, mocked_kernel: MockedKernel
    ) -> None:
        requests = (
            ExecuteCellCommand(cell_id="intro", code='mo.md("Intro")'),
            ExecuteCellCommand(cell_id="mo", code="import marimo as mo"),
            ExecuteCellCommand(cell_id="body", code='mo.md("Body")'),
            ExecuteCellCommand(cell_id="tail", code="x = 1"),
        )
        outputs_before_compile: dict[CellId_t, list[CellId_t]] = {}

        def observe(code: str, cell_id: CellId_t, **kwargs: Any) -> CellImpl:
            outputs_before_compile[cell_id] = [
                op.cell_id
                for op in mocked_kernel.stream.cell_notifications
                if op.output is not None
            ]
            return compile_cell(code, cell_id=cell_id, **kwargs)

        with patch(
            "marimo._runtime.runtime.compile_cell", side_effect=observe
        ):
            await mocked_kernel.k.instantiate(
                CreateNotebookCommand(
                    execution_requests=requests,
                    cell_ids=tuple(r.cell_id for r in requests),
                    auto_run=False,
                    set_ui_element_value_request=UpdateUIElementCommand(
                        object_ids=[], values=[]
                    ),
                )
            )

        assert outputs_before_compile == {
            "intro": [],
            "mo": [],
            "body": ["intro"],
            "tail": ["intro", "body"],
        }

    @pytest.mark.parametrize("auto_run", [True, False])
    @pytest.mark.parametrize("with_markdown", [True, False])
    async def test_startup_compiles_cells_once(
        self, k: Kernel, auto_run: bool, with_markdown: bool
    ) -> None:
        requests = [
            ExecuteCellCommand(cell_id="value", code="x = 1"),
            ExecuteCellCommand(cell_id="dependent", code="y = x + 1"),
            ExecuteCellCommand(cell_id="invalid", code="z ="),
        ]
        if with_markdown:
            requests.extend(
                [
                    ExecuteCellCommand(
                        cell_id="mo", code="import marimo as mo"
                    ),
                    ExecuteCellCommand(cell_id="md", code='mo.md("hello")'),
                ]
            )
        with patch(
            "marimo._runtime.runtime.compile_cell", wraps=compile_cell
        ) as compile_mock:
            await k.instantiate(
                CreateNotebookCommand(
                    execution_requests=requests,
                    cell_ids=tuple(r.cell_id for r in requests),
                    auto_run=auto_run,
                    set_ui_element_value_request=UpdateUIElementCommand(
                        object_ids=[], values=[]
                    ),
                )
            )
            if not auto_run:
                await k.edit_cells(
                    EditCellsCommand(
                        codes={
                            cid: r.code
                            for cid, r in k._pending_execution_requests.items()
                        },
                        configs={},
                        delete_ids=[],
                    )
                )
                await k.run(list(k._pending_execution_requests.values()))
            assert compile_mock.call_count == len(requests)

        assert k.globals["y"] == 2
        assert isinstance(k.errors["invalid"][0], MarimoSyntaxError)
        assert not k._startup_cell_cache

    async def test_startup_cache_after_edit_and_delete(
        self, k: Kernel
    ) -> None:
        requests = [
            ExecuteCellCommand(cell_id="edited", code="x = 1"),
            ExecuteCellCommand(cell_id="deleted", code="y = 1"),
        ]
        await k.instantiate(
            CreateNotebookCommand(
                execution_requests=requests,
                cell_ids=tuple(r.cell_id for r in requests),
                auto_run=False,
                set_ui_element_value_request=UpdateUIElementCommand(
                    object_ids=[], values=[]
                ),
            )
        )
        await k.delete_cell(DeleteCellCommand(cell_id="deleted"))
        await k.run([ExecuteCellCommand(cell_id="edited", code="x = 2")])
        assert k.globals["x"] == 2
        assert "y" not in k.globals
        assert not k._startup_cell_cache

    @pytest.mark.parametrize(
        "action",
        ["edit", "delete", "batch_delete", "reload", "rename", "close"],
    )
    async def test_startup_cache_releases_unused_cells(
        self, k: Kernel, action: str
    ) -> None:
        await k.instantiate(
            CreateNotebookCommand(
                execution_requests=[
                    ExecuteCellCommand(cell_id="cell", code="x = 1")
                ],
                cell_ids=("cell",),
                auto_run=False,
                set_ui_element_value_request=UpdateUIElementCommand(
                    object_ids=[], values=[]
                ),
            )
        )
        compiled = k._startup_cell_cache._entries["cell"][1]
        assert compiled is not None
        cell_ref = weakref.ref(compiled)
        del compiled

        if action == "edit":
            await k.edit_cells(
                EditCellsCommand(
                    codes={"cell": "x = 2"}, configs={}, delete_ids=[]
                )
            )
        elif action == "delete":
            await k.delete_cell(DeleteCellCommand(cell_id="cell"))
        elif action == "batch_delete":
            await k.edit_cells(
                EditCellsCommand(codes={}, configs={}, delete_ids=["cell"])
            )
        elif action == "reload":
            await k.sync_graph(cells={}, run_ids=[], delete_ids=["cell"])
        elif action == "rename":
            await k.rename_file("renamed.py")
        else:
            k.teardown()

        gc.collect()
        assert cell_ref() is None
        assert not k._startup_cell_cache
        if action == "edit":
            await k.run_stale_cells()
            assert k.globals["x"] == 2
        elif action == "rename":
            await k.run_stale_cells()
            assert k.globals["x"] == 1
        elif action != "close":
            await k.run_stale_cells()
            assert "x" not in k.globals

    @pytest.mark.parametrize("failure", ["markdown", "run", "cancel"])
    async def test_failed_startup_clears_cache(
        self, k: Kernel, failure: str
    ) -> None:
        target = (
            "marimo._output.md.md"
            if failure == "markdown"
            else "marimo._runtime.runtime.Kernel.run"
        )
        error = asyncio.CancelledError if failure == "cancel" else RuntimeError
        with patch(target, side_effect=error), pytest.raises(error):
            await k.instantiate(
                CreateNotebookCommand(
                    execution_requests=[
                        ExecuteCellCommand(
                            cell_id="mo", code="import marimo as mo"
                        ),
                        ExecuteCellCommand(
                            cell_id="md", code='mo.md("hello")'
                        ),
                        ExecuteCellCommand(cell_id="cell", code="x = 1"),
                    ],
                    cell_ids=("mo", "md", "cell"),
                    auto_run=failure != "markdown",
                    set_ui_element_value_request=UpdateUIElementCommand(
                        object_ids=[], values=[]
                    ),
                )
            )
        assert not k._startup_cell_cache

    async def test_markdown_cells_rendered_on_instantiate(
        self, mocked_kernel: MockedKernel
    ) -> None:
        """Test that markdown cells are rendered and marked as completed on instantiate."""
        k = mocked_kernel.k
        stream = mocked_kernel.stream

        # Create execution requests with markdown and regular cells
        markdown_cell_code = (
            'mo.md("# Hello World\\n\\nThis is **markdown**.")'
        )
        regular_cell_code = "x = 1"

        execution_requests = [
            ExecuteCellCommand(cell_id="md_cell", code=markdown_cell_code),
            ExecuteCellCommand(cell_id="regular_cell", code=regular_cell_code),
        ]

        # Clear stream before instantiate
        stream.messages.clear()

        # Add a cell that exports 'mo' to enable markdown processing
        # This simulates the scenario where marimo has been imported
        execution_requests.append(
            ExecuteCellCommand(cell_id="mo_import", code="import marimo as mo")
        )

        # Create a creation request with auto_run=False to trigger the markdown handling
        creation_request = CreateNotebookCommand(
            execution_requests=execution_requests,
            cell_ids=tuple(cell.cell_id for cell in execution_requests),
            auto_run=False,
            set_ui_element_value_request=UpdateUIElementCommand(
                object_ids=[],
                values=[],
            ),
        )

        # Instantiate the kernel
        await k.instantiate(creation_request)

        # Check that markdown cell was removed from uninstantiated requests
        assert "md_cell" not in k._pending_execution_requests
        # Regular cell should still be there
        assert "regular_cell" in k._pending_execution_requests

        # Check that the markdown cell output was broadcast
        notifications = [
            deserialize_kernel_message(msg) for msg in stream.messages
        ]
        cell_notifications = [
            op for op in notifications if isinstance(op, CellNotification)
        ]

        # Find operations for the markdown cell
        md_cell_notifications = [
            op for op in cell_notifications if op.cell_id == "md_cell"
        ]

        # Check that there's an output operation with HTML content
        output_ops = [
            op for op in md_cell_notifications if op.output is not None
        ]
        assert len(output_ops) == 1

        output_op = output_ops[0]
        assert output_op.output.channel == CellChannel.OUTPUT
        assert output_op.output.mimetype == "text/markdown"
        assert "Hello World" in output_op.output.data
        assert "<h1" in output_op.output.data  # Should be rendered as HTML
        assert output_op.status == "idle"

        # The rendered markdown is the result of an execution of its cell,
        # and no other cell has one.
        executions = [
            op for op in notifications if isinstance(op, ExecutionNotification)
        ]
        assert [(op.cell_id, op.phase) for op in executions] == [
            ("md_cell", "planned"),
            ("md_cell", "running"),
            ("md_cell", "completed"),
        ]
        assert {op.execution_id for op in executions} == {
            output_op.execution_id
        }
        assert executions[0].code_fingerprint == (
            execution_requests[0].code_fingerprint
        )

    @pytest.mark.skipif(
        sys.version_info < (3, 14), reason="Template strings only on 3.14"
    )
    async def test_non_markdown_cells_alt_strings(
        self, mocked_kernel: MockedKernel
    ) -> None:
        """Test that non-markdown cells are not affected by markdown handling."""
        k = mocked_kernel.k
        stream = mocked_kernel.stream

        # Create execution requests with markdown and regular cells
        r_markdown_cell_code = "mo.md(r'\\n')"
        f_markdown_cell_code = "mo.md(f'{10*10}')"
        t_markdown_cell_code = "mo.md(t'{10*10}')"
        f_markdown_cell_code_escaped = "mo.md(f'{{mo}}')"
        t_markdown_cell_code_escaped = "mo.md(t'{{mo}}')"

        execution_requests = [
            ExecuteCellCommand(cell_id="md_cell_r", code=r_markdown_cell_code),
            ExecuteCellCommand(cell_id="md_cell_f", code=f_markdown_cell_code),
            ExecuteCellCommand(cell_id="md_cell_t", code=t_markdown_cell_code),
            ExecuteCellCommand(
                cell_id="md_cell_fe", code=f_markdown_cell_code_escaped
            ),
            ExecuteCellCommand(
                cell_id="md_cell_te", code=t_markdown_cell_code_escaped
            ),
            ExecuteCellCommand(
                cell_id="mo_import", code="import marimo as mo"
            ),
        ]

        creation_request = CreateNotebookCommand(
            execution_requests=execution_requests,
            cell_ids=tuple(cell.cell_id for cell in execution_requests),
            auto_run=False,
            set_ui_element_value_request=UpdateUIElementCommand(
                object_ids=[],
                values=[],
            ),
        )

        # Instantiate the kernel
        await k.instantiate(creation_request)

        # Check that interpolated markdown cells are not matched
        assert "md_cell_f" in k._pending_execution_requests
        assert "md_cell_t" in k._pending_execution_requests

        # Without any interpolation can match for rendering
        assert "md_cell_fe" not in k._pending_execution_requests
        assert "md_cell_te" not in k._pending_execution_requests
        assert "md_cell_r" not in k._pending_execution_requests

    async def test_non_markdown_cells_single_call(
        self, mocked_kernel: MockedKernel
    ) -> None:
        """Test that non-markdown cells are not affected by markdown handling."""
        k = mocked_kernel.k
        stream = mocked_kernel.stream

        # Create execution requests with markdown and regular cells
        markdown_cell_code = "mo.md(mo.ui)"
        regular_cell_code = "x = 0"

        execution_requests = [
            ExecuteCellCommand(cell_id="md_cell", code=markdown_cell_code),
            ExecuteCellCommand(cell_id="regular_cell", code=regular_cell_code),
            ExecuteCellCommand(
                cell_id="mo_import", code="import marimo as mo"
            ),
        ]

        creation_request = CreateNotebookCommand(
            execution_requests=execution_requests,
            cell_ids=tuple(cell.cell_id for cell in execution_requests),
            auto_run=False,
            set_ui_element_value_request=UpdateUIElementCommand(
                object_ids=[],
                values=[],
            ),
        )

        # Instantiate the kernel
        await k.instantiate(creation_request)

        # Check that markdown cell is also in uninstantiated requests-
        # since it does not contain a string
        assert "md_cell" in k._pending_execution_requests
        # Regular cell should still be there
        assert "regular_cell" in k._pending_execution_requests

    async def test_non_markdown_cells_not_affected(
        self, mocked_kernel: MockedKernel
    ) -> None:
        """Test that non-markdown cells are not affected by markdown handling."""
        k = mocked_kernel.k
        stream = mocked_kernel.stream

        # Create execution requests with only regular cells
        execution_requests = [
            ExecuteCellCommand(cell_id="cell1", code="x = 1"),
            ExecuteCellCommand(cell_id="cell2", code="y = 2"),
        ]

        creation_request = CreateNotebookCommand(
            execution_requests=execution_requests,
            cell_ids=tuple(cell.cell_id for cell in execution_requests),
            auto_run=False,
            set_ui_element_value_request=UpdateUIElementCommand(
                object_ids=[],
                values=[],
            ),
        )

        stream.messages.clear()
        await k.instantiate(creation_request)

        # All cells should remain in uninstantiated requests
        assert "cell1" in k._pending_execution_requests
        assert "cell2" in k._pending_execution_requests

    async def test_malformed_markdown_cells_stay_uninstantiated(
        self, mocked_kernel: MockedKernel
    ) -> None:
        """Test that cells with syntax errors are marked as stale, not processed."""
        k = mocked_kernel.k
        stream = mocked_kernel.stream

        # Create execution requests with malformed markdown cell
        execution_requests = [
            ExecuteCellCommand(
                cell_id="bad_cell", code="mo.md("
            ),  # Syntax error
            ExecuteCellCommand(cell_id="good_md", code='mo.md("# Good")'),
        ]

        stream.messages.clear()

        # Add a cell that exports 'mo' to enable markdown processing
        # This simulates the scenario where marimo has been imported
        execution_requests.append(
            ExecuteCellCommand(cell_id="mo_import", code="import marimo as mo")
        )

        creation_request = CreateNotebookCommand(
            execution_requests=execution_requests,
            cell_ids=tuple(cell.cell_id for cell in execution_requests),
            auto_run=False,
            set_ui_element_value_request=UpdateUIElementCommand(
                object_ids=[],
                values=[],
            ),
        )

        await k.instantiate(creation_request)

        # Bad cell should remain in uninstantiated requests
        assert "bad_cell" in k._pending_execution_requests
        # Good markdown cell should be removed
        assert "good_md" not in k._pending_execution_requests

        # Check operations
        cell_notifications = [
            deserialize_kernel_message(msg) for msg in stream.messages
        ]
        cell_notifications = [
            op for op in cell_notifications if isinstance(op, CellNotification)
        ]

        # Good cell should have output and be marked as not stale
        good_cell_notifications = [
            op for op in cell_notifications if op.cell_id == "good_md"
        ]
        good_output_ops = [
            op for op in good_cell_notifications if op.output is not None
        ]
        assert len(good_output_ops) == 1
        assert "Good" in good_output_ops[0].output.data

    async def test_no_mo_available_leaves_cells_uninstantiated(
        self, mocked_kernel: MockedKernel
    ) -> None:
        """Test that when 'mo' is not available, no cell is instantiated."""
        k = mocked_kernel.k
        stream = mocked_kernel.stream

        # Create execution requests with markdown cells
        execution_requests = [
            ExecuteCellCommand(cell_id="md_cell1", code='mo.md("# Hello")'),
            ExecuteCellCommand(cell_id="md_cell2", code='mo.md("## World")'),
            ExecuteCellCommand(cell_id="regular_cell", code="x = 1"),
        ]

        creation_request = CreateNotebookCommand(
            execution_requests=execution_requests,
            cell_ids=tuple(cell.cell_id for cell in execution_requests),
            auto_run=False,
            set_ui_element_value_request=UpdateUIElementCommand(
                object_ids=[],
                values=[],
            ),
        )

        stream.messages.clear()

        # Ensure 'mo' is not in graph definitions by starting with empty graph
        assert "mo" not in k.graph.definitions

        await k.instantiate(creation_request)

        # All cells should remain in uninstantiated requests since mo is not available
        assert "md_cell1" in k._pending_execution_requests
        assert "md_cell2" in k._pending_execution_requests
        assert "regular_cell" in k._pending_execution_requests

        cell_notifications = [
            deserialize_kernel_message(msg) for msg in stream.messages
        ]
        cell_notifications = [
            op for op in cell_notifications if isinstance(op, CellNotification)
        ]

        # No cells should have output operations
        output_ops = [op for op in cell_notifications if op.output is not None]
        assert len(output_ops) == 0


def _parse_error_output(cell_notification: CellNotification) -> list[Error]:
    error_output = cell_notification.output
    assert error_output is not None
    assert error_output.channel == CellChannel.MARIMO_ERROR
    assert error_output.mimetype == "application/vnd.marimo+error"
    data = error_output.data
    return cast(list[Error], data)


def _filter_to_error_ops(
    cell_notifications: list[CellNotification],
) -> list[CellNotification]:
    return [
        op
        for op in cell_notifications
        if op.output is not None
        and op.output.channel == CellChannel.MARIMO_ERROR
    ]


@pytest.mark.parametrize(
    ("code", "is_marimo_bug"),
    [
        (
            (
                "from marimo._core.errors import MarimoBugError\n"
                "raise MarimoBugError('broken invariant')"
            ),
            True,
        ),
        ("raise RuntimeError('broken invariant')", False),
        (
            (
                "class MarimoBugError(RuntimeError):\n    pass\n"
                "raise MarimoBugError('broken invariant')"
            ),
            False,
        ),
    ],
)
async def test_marimo_bug_classification(
    mocked_kernel: MockedKernel,
    exec_req: ExecReqProvider,
    code: str,
    is_marimo_bug: bool,
) -> None:
    await mocked_kernel.k.run([exec_req.get(code)])
    errors = _parse_error_output(
        _filter_to_error_ops(mocked_kernel.stream.cell_notifications)[0]
    )
    assert len(errors) == 1
    error = errors[0]
    assert isinstance(error, MarimoExceptionRaisedError)
    assert error.is_marimo_bug is is_marimo_bug
    assert error.msg == "broken invariant"
    assert error.traceback is not None


async def test_marimo_bug_is_not_inherited_by_descendants(
    mocked_kernel: MockedKernel, exec_req: ExecReqProvider
) -> None:
    await mocked_kernel.k.run(
        [
            exec_req.get(
                "from marimo._core.errors import MarimoBugError\n"
                "x = 1\n"
                "raise MarimoBugError('broken invariant')"
            ),
            exec_req.get("y = x"),
        ]
    )
    raising, descendant = (
        _parse_error_output(op)[0]
        for op in _filter_to_error_ops(mocked_kernel.stream.cell_notifications)
    )
    assert isinstance(raising, MarimoExceptionRaisedError)
    assert raising.is_marimo_bug
    assert isinstance(descendant, MarimoExceptionRaisedError)
    assert descendant.exception_type == ANCESTOR_RAISED
    assert not descendant.is_marimo_bug


async def test_marimo_bug_redacted_in_run_mode(
    run_mode_kernel: MockedKernel, exec_req: ExecReqProvider
) -> None:
    await run_mode_kernel.k.run(
        [
            exec_req.get(
                "from marimo._core.errors import MarimoBugError\n"
                "raise MarimoBugError('secret invariant details')"
            )
        ]
    )
    errors = _parse_error_output(
        _filter_to_error_ops(run_mode_kernel.stream.cell_notifications)[0]
    )
    assert len(errors) == 1
    assert isinstance(errors[0], MarimoInternalError)
    assert "secret invariant details" not in errors[0].msg


class TestLaunchKernelEventLoop:
    """Event-loop policy / factory selection in launch_kernel.

    The kernel subprocess must run on the Windows ProactorEventLoop so
    user code can use asyncio.create_subprocess_exec() and other APIs
    the SelectorEventLoop does not implement. The server keeps the
    SelectorEventLoop because ConnectionDistributor relies on
    loop.add_reader().

    Each test exercises a single (platform, python-version) branch and
    skips when the current runner doesn't match it. CI runs across all
    major operating systems, so every branch is covered somewhere.
    """

    _HEAVY_DEPENDENCY_TARGETS = [
        "marimo._runtime.runtime.restore_signals",
        "marimo._runtime.runtime.ThreadSafeStream",
        "marimo._runtime.runtime.ThreadSafeStdout",
        "marimo._runtime.runtime.ThreadSafeStderr",
        "marimo._runtime.runtime.ThreadSafeStdin",
        "marimo._runtime.runtime.marimo_pdb.MarimoPdb",
        "marimo._runtime.runtime.Kernel",
        "marimo._runtime.kernel_lifecycle.initialize_kernel_context",
        "marimo._runtime.runtime.patches.patch_main_module",
        "marimo._output.formatters.formatters.register_formatters",
    ]

    class _StopAfterAsyncioRun(Exception):
        """Sentinel raised from the mocked asyncio.run so we skip the
        post-run teardown path (which touches a runtime context we
        haven't initialized)."""

    @classmethod
    def _fake_asyncio_run(
        cls, coro: Coroutine[Any, Any, Any], **_kwargs: Any
    ) -> None:
        # Close the never-awaited coroutine to suppress the
        # RuntimeWarning, then bail so we don't execute the post-run
        # teardown.
        coro.close()
        raise cls._StopAfterAsyncioRun

    @classmethod
    def _call_launch_kernel(cls, *, is_edit_mode: bool) -> None:
        with pytest.raises(cls._StopAfterAsyncioRun):
            launch_kernel(
                control_queue=MagicMock(),
                set_ui_element_queue=MagicMock(),
                completion_queue=MagicMock(),
                input_queue=MagicMock(),
                stream_queue=MagicMock(),
                stream_target=None,
                is_edit_mode=is_edit_mode,
                configs={},
                app_metadata=default_app_metadata(),
                user_config=DEFAULT_CONFIG,
                virtual_file_storage=None,
                redirect_console_to_browser=False,
            )

    @pytest.fixture
    def harness(self):
        """Neutralize launch_kernel's heavy dependencies so the test
        only observes the event-loop policy / loop_factory decision."""
        with ExitStack() as stack:
            for target in self._HEAVY_DEPENDENCY_TARGETS:
                stack.enter_context(patch(target))
            # Swap the whole signal module ref to avoid registering real
            # SIGINT/SIGTERM/SIGBREAK handlers in the test process.
            stack.enter_context(
                patch("marimo._runtime.runtime.signal", new=MagicMock())
            )
            run_mock = MagicMock(side_effect=self._fake_asyncio_run)
            stack.enter_context(patch("asyncio.run", run_mock))
            yield run_mock

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="exercises the non-Windows branch",
    )
    def test_non_windows_does_not_change_event_loop_policy(self, harness):
        with patch.object(asyncio, "set_event_loop_policy") as set_policy:
            self._call_launch_kernel(is_edit_mode=True)

        set_policy.assert_not_called()
        assert harness.call_count == 1
        assert "loop_factory" not in harness.call_args.kwargs

    @pytest.mark.skipif(
        sys.platform != "win32" or sys.version_info >= (3, 14),
        reason="exercises the Windows pre-3.14 branch",
    )
    def test_windows_pre_314_installs_proactor_event_loop_policy(
        self, harness
    ):
        with (
            patch.object(
                asyncio, "WindowsProactorEventLoopPolicy"
            ) as policy_cls,
            patch.object(asyncio, "set_event_loop_policy") as set_policy,
        ):
            self._call_launch_kernel(is_edit_mode=True)

        policy_cls.assert_called_once_with()
        set_policy.assert_called_once_with(policy_cls.return_value)
        # Pre-3.14 uses the policy API, not loop_factory.
        assert "loop_factory" not in harness.call_args.kwargs

    @pytest.mark.skipif(
        sys.platform != "win32" or sys.version_info < (3, 14),
        reason="exercises the Windows 3.14+ branch",
    )
    def test_windows_314_plus_uses_proactor_loop_factory(self, harness):
        # Event loop policies are deprecated in 3.14; launch_kernel must
        # pass ProactorEventLoop as the loop_factory to asyncio.run
        # instead of mutating the global policy.
        with (
            patch.object(asyncio, "ProactorEventLoop") as proactor_cls,
            patch.object(asyncio, "set_event_loop_policy") as set_policy,
        ):
            self._call_launch_kernel(is_edit_mode=True)

        set_policy.assert_not_called()
        assert harness.call_args.kwargs.get("loop_factory") is proactor_cls

    @pytest.mark.skipif(
        sys.platform != "win32",
        reason="run-mode guard is only meaningful on Windows",
    )
    def test_run_mode_on_windows_does_not_touch_event_loop_policy(
        self, harness
    ):
        # Run mode (not edit, not IPC) runs in-process on the server's
        # loop and must NOT mutate the event loop policy — the server
        # uses the Selector loop for ConnectionDistributor.add_reader().
        with patch.object(asyncio, "set_event_loop_policy") as set_policy:
            self._call_launch_kernel(is_edit_mode=False)

        set_policy.assert_not_called()
        assert "loop_factory" not in harness.call_args.kwargs


async def test_pending_cells_reuse_compilation(k: Kernel) -> None:
    requests = [
        ExecuteCellCommand(cell_id="parent", code="x = 1"),
        ExecuteCellCommand(cell_id="leaf", code="y = x + 1"),
        ExecuteCellCommand(cell_id="unrelated", code="z = 0"),
    ]
    await k.instantiate(
        CreateNotebookCommand(
            execution_requests=requests,
            cell_ids=tuple(r.cell_id for r in requests),
            auto_run=False,
            set_ui_element_value_request=UpdateUIElementCommand(
                object_ids=[], values=[]
            ),
        )
    )
    with patch(
        "marimo._runtime.runtime.compile_cell", wraps=compile_cell
    ) as compiler:
        for _ in range(2):
            assert k.prepare_execution_requests([requests[2]]) == [requests[2]]
        compiler.assert_not_called()

        await k.edit_cells(
            EditCellsCommand(
                codes={"parent": "x = 2"}, configs={}, delete_ids=[]
            )
        )
        for _ in range(2):
            prepared = k.prepare_execution_requests([requests[1]])
            assert {r.cell_id: r.code for r in prepared} == {
                "leaf": "y = x + 1",
                "parent": "x = 2",
            }
        compiler.assert_called_once_with("x = 2", cell_id="parent")
        await k.run(prepared)
        compiler.assert_called_once()
    assert k.globals["y"] == 3


async def test_executor_resolved_once_per_kernel(k: Kernel) -> None:
    from marimo._runtime.executor import resolve_executor

    with patch(
        "marimo._runtime.runtime.resolve_executor", wraps=resolve_executor
    ) as resolver:
        await k.run([ExecuteCellCommand(cell_id="cell", code="x = 1")])
        await k.run([ExecuteCellCommand(cell_id="cell", code="x = 2")])
        await k.run_scratchpad("1 + 1")
        resolver.assert_called_once()


@pytest.mark.parametrize("replace", [False, True])
def test_missing_package_alert_after_mutation(
    k: Kernel, replace: bool
) -> None:
    k.mutate_graph(
        [
            ExecuteCellCommand(
                cell_id="cell", code="import missing_package_8787"
            )
        ],
        [],
    )
    with patch.object(
        k.packages_callbacks, "send_missing_packages_alert"
    ) as alert:
        if replace:
            k.mutate_graph(
                [ExecuteCellCommand(cell_id="cell", code="x = 1")], []
            )
        else:
            k.mutate_graph([], [DeleteCellCommand(cell_id="cell")])
        alert.assert_called_once_with(set())


@pytest.mark.parametrize("size", [10, 100])
async def test_per_run_work_budget(k: Kernel, size: int) -> None:
    from marimo._runtime.executor import resolve_executor

    requests = [
        ExecuteCellCommand(cell_id=CellId_t(str(i)), code=f"x_{i} = {i}")
        for i in range(size)
    ]
    await k.instantiate(
        CreateNotebookCommand(
            execution_requests=requests,
            cell_ids=tuple(r.cell_id for r in requests),
            auto_run=False,
            set_ui_element_value_request=UpdateUIElementCommand(
                object_ids=[], values=[]
            ),
        )
    )
    with assert_call_budget({compile_cell: 0, resolve_executor: 1}):
        for _ in range(3):
            await k.run(k.prepare_execution_requests([requests[-1]]))

    # Registering and invalidating many cells must not rescan imports per cell.
    with assert_call_budget({k.module_registry.missing_modules: 1}):
        k.mutate_graph(requests, [])
    with assert_call_budget({k.module_registry.missing_modules: 0}):
        for request in requests:
            k._invalidate_cell_state(request.cell_id)


@pytest.mark.parametrize("size", [8, 64])
async def test_dependency_chain_rerun_budget(k: Kernel, size: int) -> None:
    requests = [
        ExecuteCellCommand(
            cell_id=CellId_t(str(i)),
            code=f"x_{i} = x_{i - 1} + 1" if i else "x_0 = 0",
        )
        for i in range(size)
    ]
    await k.run(requests)
    midpoint = requests[size // 2].cell_id
    await k.set_cell_config(
        UpdateCellConfigCommand(configs={midpoint: {"disabled": True}})
    )

    with assert_call_budget(
        {
            k.graph.disabled_cells: 1,
            k.graph.is_disabled: 0,
            k._dispose_descendants: 1,
            k.graph.descendants: 0,
            get_context().cell_lifecycle_registry.dispose: size,
            k._variable_declarations: 0,
        }
    ):
        await k.run(requests[:1])

    assert k.globals[f"x_{size // 2 - 1}"] == size // 2 - 1
    assert f"x_{size - 1}" not in k.globals
    assert k.graph.cells[requests[-1].cell_id].disabled_transitively

    # A changed declaration needs one rebuild, regardless of the name count.
    with assert_call_budget(
        {k._variable_declarations: 1, k.graph.get_referring_cells: 0}
    ):
        await k.run(
            [ExecuteCellCommand(cell_id=CellId_t("new"), code="y = x_0")]
        )
    assert k.globals["y"] == 0


def test_executor_cache_is_owned_by_each_kernel() -> None:
    from marimo._runtime.executor import resolve_executor

    with patch(
        "marimo._runtime.runtime.resolve_executor", wraps=resolve_executor
    ) as resolver:
        with mocked_kernel_session() as first:
            resolver.assert_not_called()
            first_executor = first.kernel._executor
            assert first.kernel._executor is first_executor
        with mocked_kernel_session() as second:
            assert second.kernel._executor is not first_executor
        assert resolver.call_count == 2


@pytest.mark.parametrize("action", ["rerun", "replace", "delete"])
async def test_cell_cleanup_includes_virtual_files_without_widgets(
    mocked_kernel: MockedKernel, exec_req: ExecReqProvider, action: str
) -> None:
    kernel = mocked_kernel.k
    await kernel.run([exec_req.get("import marimo as mo")])
    cell = exec_req.get("mo.Html('<img src=\"/@file/old.png\">')")
    await kernel.run([cell])
    mocked_kernel.stream.messages.clear()

    if action == "delete":
        await kernel.delete_cell(DeleteCellCommand(cell_id=cell.cell_id))
    elif action == "replace":
        await kernel.run([exec_req.get_with_id(cell.cell_id, "None")])
    else:
        await kernel.run([cell])

    assert (
        RemoveUIElementsNotification(cell_id=cell.cell_id)
        in mocked_kernel.stream.parsed_operations
    )


async def test_cached_widget_cleanup_before_replacement(
    mocked_kernel: MockedKernel, exec_req: ExecReqProvider
) -> None:
    kernel = mocked_kernel.k
    await kernel.run(
        [
            exec_req.get("import functools"),
            exec_req.get("import marimo as mo"),
            exec_req.get(
                "@functools.lru_cache\ndef slider():\n    return mo.ui.slider(0, 10)"
            ),
        ]
    )
    cell = exec_req.get("s = slider()\ns")
    await kernel.run([cell])
    original = kernel.globals["s"]
    await kernel.run([cell])
    assert kernel.globals["s"] is original
    mocked_kernel.stream.messages.clear()

    await kernel.run(
        [exec_req.get_with_id(cell.cell_id, "s = mo.ui.slider(20, 30)\ns")]
    )

    replacement = kernel.globals["s"]
    assert (replacement._id, replacement.value) == (original._id, 20)
    messages = mocked_kernel.stream.parsed_operations
    cleanup = messages.index(
        RemoveUIElementsNotification(cell_id=cell.cell_id)
    )
    output = next(
        i
        for i, message in enumerate(messages)
        if isinstance(message, CellNotification)
        and message.cell_id == cell.cell_id
        and message.output is not None
    )
    assert cleanup < output


@pytest.mark.parametrize("installed", [True, False])
def test_startup_imports(tmp_path: pathlib.Path, installed: bool) -> None:
    import importlib

    from marimo._runtime.runtime import _startup_imports

    notebook = tmp_path / "project"
    notebook.mkdir()
    package = notebook / "comm"
    package.mkdir()
    (package / "__init__.py").write_text("local = True")
    (notebook / "getpass.py").write_text("local = True")
    (tmp_path / "getpass.py").write_text("local = False")
    if installed:
        (tmp_path / "comm.py").write_text("local = False")

    with (
        patch.dict(sys.modules),
        patch.object(sys, "path", [str(notebook), str(tmp_path)]),
    ):
        sys.modules.pop("comm", None)
        sys.modules.pop("getpass", None)
        with _startup_imports(str(notebook / "app.py")):
            assert not importlib.import_module("getpass").local
            if installed:
                assert not importlib.import_module("comm").local
            else:
                with pytest.raises(ModuleNotFoundError):
                    importlib.import_module("comm")

        sys.modules.pop("comm", None)
        assert importlib.import_module("comm").local


def test_kernel_startup_imports(tmp_path: pathlib.Path) -> None:
    for name in ("getpass", "webbrowser"):
        (tmp_path / f"{name}.py").write_text("local = True")
    (tmp_path / "local_helper.py").write_text("value = 42")
    with patch.dict(sys.modules), patch.object(sys, "path", sys.path.copy()):
        sys.modules.pop("getpass", None)
        sys.modules.pop("webbrowser", None)
        with mocked_kernel_session(
            app_metadata=default_app_metadata(
                filename=str(tmp_path / "app.py")
            ),
        ):
            for name in ("getpass", "webbrowser"):
                assert not hasattr(sys.modules[name], "local")
            assert __import__("local_helper").value == 42
