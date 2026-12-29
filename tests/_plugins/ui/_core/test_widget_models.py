# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING

import msgspec
import pytest

from marimo._core import protocol
from marimo._messaging.notification import (
    FunctionCallResultNotification,
    ModelCallResultNotification,
    ModelPatchedNotification,
    ModelPostedNotification,
    ModelPublishedNotification,
    ModelRemovedNotification,
    ModelWriteResultNotification,
)
from marimo._plugins.stateless.lazy import LoadResponse
from marimo._runtime.commands import (
    CallModelCommand,
    ExecuteCellCommand,
    ExecuteCellsCommand,
    ExecuteScratchpadCommand,
    InvokeFunctionCommand,
    UpdateUIElementCommand,
    WriteModelCommand,
)
from marimo._types.ids import CellId_t, RequestId
from tests._runtime._helpers.factories import default_app_metadata
from tests._runtime._helpers.session import mocked_kernel_session

if TYPE_CHECKING:
    from collections.abc import Iterator

    from tests._runtime._helpers.session import TestKernel


@pytest.fixture
def editor() -> Iterator[TestKernel]:
    with mocked_kernel_session(
        app_metadata=default_app_metadata(publish_widget_models=True)
    ) as tk:
        yield tk


def command(code: str, cell: str = "widget") -> ExecuteCellsCommand:
    return ExecuteCellsCommand(
        execution_requests=[
            ExecuteCellCommand(cell_id=CellId_t(cell), code=code)
        ]
    )


async def write_model(
    editor: TestKernel,
    model_id: protocol.ModelId,
    state: dict[str, protocol.JsonValue],
) -> ModelWriteResultNotification:
    await editor.kernel.handle_message(
        WriteModelCommand(
            write_id="test", model_id=model_id, state=state, request=None
        )
    )
    [reply] = [
        op
        for op in editor.stream.operations
        if isinstance(op, ModelWriteResultNotification)
    ]
    return reply


@pytest.mark.parametrize(
    "output",
    [
        "mo.vstack([mo.ui.slider(0, 10)])",
        "mo.md(f'{mo.ui.slider(0, 10)}')",
        "mo.callout(mo.callout(mo.ui.slider(0, 10)))",
    ],
)
async def test_layout_retains_unnamed_slider(
    editor: TestKernel, output: str
) -> None:
    await editor.kernel.handle_message(
        command("import marimo as mo\n" + output)
    )
    [model] = [
        op.model
        for op in editor.stream.operations
        if isinstance(op, ModelPublishedNotification)
    ]
    assert not any(
        isinstance(op, ModelRemovedNotification)
        for op in editor.stream.operations
    )
    await editor.kernel.handle_message(command("42"))
    assert [
        op.model_id
        for op in editor.stream.operations
        if isinstance(op, ModelRemovedNotification)
    ] == [model.id]


@pytest.mark.parametrize(
    "element", ["mo.ui.slider(0, 10)", "lambda: mo.ui.slider(0, 10)"]
)
async def test_lazy_slider_lives_with_its_cell(
    editor: TestKernel, element: str
) -> None:
    await editor.kernel.handle_message(
        command(
            f"import marimo as mo\npanel = mo.lazy({element})\nmo.ui.slider(0, 5)"
        )
    )
    await editor.kernel.handle_message(
        InvokeFunctionCommand(
            function_call_id=RequestId("load"),
            namespace=editor.kernel.globals["panel"]._id,
            function_name="load",
            args={},
        )
    )
    sibling, slider, response = [
        op
        for op in editor.stream.operations
        if isinstance(
            op, (ModelPublishedNotification, FunctionCallResultNotification)
        )
    ]
    assert isinstance(sibling, ModelPublishedNotification)
    assert isinstance(slider, ModelPublishedNotification)
    assert isinstance(response, FunctionCallResultNotification)
    loaded = msgspec.convert(response.return_value, type=LoadResponse)
    assert f"data-model-id='{slider.model.id}'" in loaded.html
    reply = await write_model(editor, slider.model.id, {"value": 3})
    assert reply.result == {"value": 3}
    assert not any(
        isinstance(op, ModelRemovedNotification)
        for op in editor.stream.operations
    )
    await editor.kernel.handle_message(command("42"))
    assert {
        op.model_id
        for op in editor.stream.operations
        if isinstance(op, ModelRemovedNotification)
    } == {sibling.model.id, slider.model.id}


async def test_slider_in_named_cell_definitions(editor: TestKernel) -> None:
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\n"
            "app = mo.App()\n"
            "@app.cell\n"
            "def named_cell():\n"
            "    import marimo\n"
            "    s = marimo.ui.slider(0, 10)\n"
            "    return (s,)\n"
            "output, defs = named_cell.run()"
        )
    )
    slider = editor.kernel.globals["defs"]["s"]
    assert any(
        isinstance(op, ModelPublishedNotification)
        and op.model.id == slider._random_id
        for op in editor.stream.operations
    )
    await editor.kernel.handle_message(command("defs['s']", cell="show"))
    await editor.kernel.handle_message(
        command("observed = defs['s'].value", cell="watch")
    )
    await write_model(editor, slider._random_id, {"value": 3})
    assert editor.kernel.globals["observed"] == 3
    await editor.kernel.handle_message(command("42", cell="show"))
    assert not any(
        isinstance(op, ModelRemovedNotification)
        for op in editor.stream.operations
    )


@pytest.mark.parametrize("replacement", ["42", "", "1/0", "if :"])
async def test_scratch_display_owns_model_until_replaced(
    editor: TestKernel, replacement: str
) -> None:
    run = editor.kernel.handle_message
    await run(command("import marimo as mo"))
    await run(ExecuteScratchpadCommand(code="mo.ui.slider(0, 9)"))
    [model_id] = [
        op.model.id
        for op in editor.stream.operations
        if isinstance(op, ModelPublishedNotification)
    ]
    await run(command("x = 1", "other"))
    assert (await write_model(editor, model_id, {"value": 5})).result == {
        "value": 5
    }
    await run(ExecuteScratchpadCommand(code=replacement))
    assert [
        op.model_id
        for op in editor.stream.operations
        if isinstance(op, ModelRemovedNotification)
    ] == [model_id]


async def call_model(
    editor: TestKernel,
    model_id: protocol.ModelId,
    name: str,
    args: protocol.ModelCallRequest,
) -> ModelCallResultNotification:
    start = len(editor.stream.operations)
    await editor.kernel.handle_message(
        CallModelCommand(
            call_id="lookup",
            model_id=model_id,
            function=name,
            args=args,
            request=None,
        )
    )
    [reply] = [
        op
        for op in editor.stream.operations[start:]
        if isinstance(op, ModelCallResultNotification)
    ]
    return reply


async def test_only_declared_rpcs_run_in_the_owning_cell(
    editor: TestKernel,
) -> None:
    await editor.kernel.handle_message(
        command("""import marimo as mo
from dataclasses import replace
from marimo._plugins.ui._contracts.model import RPC
from marimo._runtime.context import get_context
from marimo._runtime.functions import EmptyArgs

class Meter(mo.ui.slider):
    _contract = replace(mo.ui.slider._contract, rpcs={"read": RPC(EmptyArgs, str)})
    async def _read(self, args):
        return get_context().cell_id
    def _private(self, args):
        raise AssertionError("must not run")

meter = Meter(0, 10)""")
    )
    model_id = editor.kernel.globals["meter"]._random_id
    assert (await call_model(editor, model_id, "read", {})).result == "widget"
    invalid = await call_model(editor, model_id, "read", {"unknown": True})
    assert invalid.found
    assert invalid.error
    assert not (await call_model(editor, model_id, "private", {})).found
    assert not any(
        isinstance(op, FunctionCallResultNotification)
        for op in editor.stream.operations
    )
    await editor.kernel.handle_message(command("pass"))
    assert not (await call_model(editor, model_id, "read", {})).found


async def test_sibling_edits_apply_before_both_confirmations(
    editor: TestKernel,
) -> None:
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\n"
            "a = mo.ui.array([mo.ui.slider(0, 10), mo.ui.slider(0, 10)])\na"
        )
    )
    array = editor.kernel.globals["a"]
    ids = [array[0]._id, array[1]._id]
    await editor.kernel.handle_message(
        UpdateUIElementCommand(
            object_ids=ids,
            values=[5, 7],
            clone_edits={ids[0]: "one", ids[1]: "two"},
        )
    )
    assert array.value == [5, 7]
    assert [
        op.message.content["edit"]
        for op in editor.stream.operations
        if isinstance(op, ModelPostedNotification)
        and isinstance(op.message.content, dict)
    ] == ["one", "two"]


@pytest.mark.parametrize(
    "parent_value", [7, 0, None], ids=["superseded", "no-op", "callback-error"]
)
async def test_clone_edit_settles_after_parent_update(
    editor: TestKernel, parent_value: int | None
) -> None:
    raises = parent_value is None
    on_change = "lambda _: 1 / 0" if raises else "None"
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\n"
            f"a = mo.ui.array([mo.ui.slider(0, 10)], on_change={on_change})\na"
        )
    )
    array = editor.kernel.globals["a"]
    child = array[0]
    initial = child.value
    await editor.kernel.handle_message(
        UpdateUIElementCommand(
            object_ids=[child._id] if raises else [child._id, array._id],
            values=[5] if raises else [5, {"0": parent_value}],
            clone_edits={child._id: "edit"},
        )
    )
    expected = 5 if raises else parent_value
    assert array.value == [expected]
    patches = [] if expected == initial else [{"value": expected}]
    assert [
        op.patch.state
        if isinstance(op, ModelPatchedNotification)
        else op.message.content
        for op in editor.stream.operations
        if isinstance(op, (ModelPatchedNotification, ModelPostedNotification))
    ] == [
        *patches,
        {
            "type": "marimo.clone.confirmed",
            "objectId": child._id,
            "edit": "edit",
        },
    ]


async def test_slider_callback_failure_reports_committed_value(
    editor: TestKernel,
) -> None:
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\n"
            "s = mo.ui.slider(0, 10, on_change=lambda _: 1 / 0)\ns"
        )
    )
    slider = editor.kernel.globals["s"]
    reply = await write_model(editor, slider._random_id, {"value": 4})
    assert isinstance(reply.result, str)
    assert [
        op.patch.state
        for op in editor.stream.operations
        if isinstance(op, ModelPatchedNotification)
    ] == [{"value": 4}]


async def test_slider_clones_publish_independent_values(
    editor: TestKernel,
) -> None:
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\n"
            "s = mo.ui.slider(0, 10)\n"
            "a = mo.ui.array([s])\n"
            "f = s.form()\nmo.vstack([s, a, f])"
        )
    )
    s = editor.kernel.globals["s"]
    array = editor.kernel.globals["a"]
    form = editor.kernel.globals["f"]
    assert {
        op.model.id
        for op in editor.stream.operations
        if isinstance(op, ModelPublishedNotification)
    } == {s._random_id, array[0]._random_id, form.element._random_id}
    assert "data-model-clone" not in s.text
    assert "data-model-clone" in form.element.text
    assert "data-model-clone" in array[0].text
    await editor.kernel.handle_message(
        UpdateUIElementCommand(
            object_ids=[array[0]._id, form.element._id],
            values=[5, 7],
            clone_edits={array[0]._id: "one", form.element._id: "two"},
        )
    )
    assert {
        op.patch.id: op.patch.state
        for op in editor.stream.operations
        if isinstance(op, ModelPatchedNotification)
    } == {
        array[0]._random_id: {"value": 5},
        form.element._random_id: {"value": 7},
    }
    assert [
        op.message.content
        for op in editor.stream.operations
        if isinstance(op, ModelPostedNotification)
    ] == [
        {"type": "marimo.clone.confirmed", "objectId": child._id, "edit": edit}
        for child, edit in [(array[0], "one"), (form.element, "two")]
    ]
    assert s.value == 0
    assert array.value == [5]
    assert form.value is None
    await editor.kernel.handle_message(
        UpdateUIElementCommand(object_ids=[form._id], values=[7])
    )
    assert form.value == 7


@pytest.mark.parametrize(
    ("args", "state"),
    [
        ("steps=[1, 3, 6]", {"value": 1.5}),
        ("0, 10", {"value": False}),
        ("0, 10", {"value": 2.5}),
        ("0, 10", {"value": 2, "extra": 3}),
        ("0, 10", {"value": 11}),
        ("0, 10, disabled=True", {"value": 2}),
    ],
)
async def test_rejected_write_preserves_slider(
    editor: TestKernel, args: str, state: dict[str, protocol.JsonValue]
) -> None:
    await editor.kernel.handle_message(
        command(f"import marimo as mo\ns = mo.ui.slider({args})")
    )
    s = editor.kernel.globals["s"]
    reply = await write_model(editor, s._random_id, state)
    assert isinstance(reply.result, str)
    assert s._value_frontend == 0


async def test_private_cache_does_not_own_a_model(editor: TestKernel) -> None:
    await editor.kernel.handle_message(
        command(
            "import functools, marimo as mo\n"
            "@functools.cache\n"
            "def cached(): return mo.ui.slider(0, 10)",
            cell="factory",
        )
    )
    show = command("s = cached()")
    await editor.kernel.handle_message(show)
    model_id = editor.kernel.globals["s"]._random_id
    await editor.kernel.handle_message(show)
    assert not any(
        isinstance(op, ModelRemovedNotification)
        for op in editor.stream.operations
    )
    await editor.kernel.handle_message(command("42"))
    await editor.kernel.handle_message(show)
    assert [
        op.name
        for op in editor.stream.operations
        if op.name.startswith("model-")
    ] == ["model-published", "model-removed", "model-published"]
    assert editor.kernel.globals["s"]._random_id == model_id
