# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import msgspec
import pytest

from marimo._ai._types import ChatMessage, ChatModelConfig
from marimo._core import protocol
from marimo._messaging.notification import (
    FunctionCallResultNotification,
    ModelCallResultNotification,
    ModelLifecycleNotification,
    ModelOpen,
    ModelPatchedNotification,
    ModelPostedNotification,
    ModelPublishedNotification,
    ModelRemovedNotification,
    ModelUpdate,
    ModelWriteResultNotification,
)
from marimo._plugins.stateless.lazy import LoadResponse
from marimo._plugins.ui._contracts.chat import (
    CancelPromptRequest,
    SendMessageRequest,
)
from marimo._runtime.commands import (
    CallModelCommand,
    ExecuteCellCommand,
    ExecuteCellsCommand,
    InvokeFunctionCommand,
    SendModelCommand,
    UpdateUIElementCommand,
    WriteModelCommand,
)
from marimo._types.ids import CellId_t, RequestId
from tests._runtime._helpers.factories import default_app_metadata
from tests._runtime._helpers.session import mocked_kernel_session

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import Literal

    from marimo._runtime.commands import CommandMessage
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


async def test_descriptor_readback_is_private_and_uses_accepted_state(
    editor: TestKernel,
) -> None:
    pytest.importorskip("anywidget._descriptor")
    await editor.kernel.handle_message(
        command(
            "from anywidget._descriptor import MimeBundleDescriptor\n"
            "class Counter:\n"
            "    count = 0\n"
            "    _repr_mimebundle_ = MimeBundleDescriptor(autodetect_observer=False)\n"
            "    def _get_anywidget_state(self, include=None):\n"
            "        return {'count': self.count, 'label': 'counter'}\n"
            "    def _set_anywidget_state(self, state):\n"
            "        self.count = min(state['count'], 10)\n"
            "counter = Counter()\n"
            "counter"
        )
    )
    counter = editor.kernel.globals["counter"]
    [model_id] = [
        protocol.ModelId(op.model_id)
        for op in editor.stream.operations
        if isinstance(op, ModelLifecycleNotification)
        and isinstance(op.message, ModelOpen)
    ]
    editor.stream.messages.clear()
    reply = await write_model(editor, model_id, {"count": 15})
    assert reply.result == {"count": 10}
    assert counter.count == 10
    assert not any(
        isinstance(op, ModelLifecycleNotification)
        for op in editor.stream.operations
    )


@pytest.mark.parametrize("mode", ["autorun", "lazy"])
async def test_anywidget_message_propagates_state(
    editor: TestKernel, mode: Literal["autorun", "lazy"]
) -> None:
    if not hasattr(pytest.importorskip("anywidget"), "AnyWidget"):
        pytest.skip("Requires the ipywidgets-based AnyWidget API")
    kernel = editor.kernel
    kernel.reactive_execution_mode = mode
    await kernel.handle_message(
        command("""import anywidget, marimo as mo
class Button(anywidget.AnyWidget):
    _esm = 'export default {}'
button = Button()
value, set_value = mo.state(0)
button.on_msg(lambda widget, content, buffers: set_value(content))""")
    )
    await kernel.handle_message(command("displayed = value()", "reader"))
    [model_id] = [
        protocol.ModelId(op.model_id)
        for op in editor.stream.operations
        if isinstance(op, ModelLifecycleNotification)
        and isinstance(op.message, ModelOpen)
        and op.message.esm_spec is not None
    ]
    await kernel.handle_message(
        SendModelCommand(
            model_id=model_id, content=1, buffers=[], request=None
        )
    )
    assert kernel.globals["value"]() == 1
    assert kernel.graph.cells[CellId_t("reader")].stale is (mode == "lazy")
    assert kernel.globals["displayed"] == (1 if mode == "autorun" else 0)


async def test_anywidget_observer_updates_siblings_without_echoing_the_write(
    editor: TestKernel,
) -> None:
    if not hasattr(pytest.importorskip("anywidget"), "AnyWidget"):
        pytest.skip("Requires the ipywidgets-based AnyWidget API")
    await editor.kernel.handle_message(
        command(
            "import anywidget, traitlets\n"
            "class Counter(anywidget.AnyWidget):\n"
            "    _esm = 'export default {}'\n"
            "    count = traitlets.Int().tag(sync=True)\n"
            "    double = traitlets.Int().tag(sync=True)\n"
            "    @traitlets.observe('count')\n"
            "    def update(self, change):\n"
            "        self.double = change.new * 2\n"
            "counter = Counter()"
        )
    )
    counter = editor.kernel.globals["counter"]
    editor.stream.messages.clear()
    reply = await write_model(editor, counter.model_id, {"count": 5})
    assert reply.result == {"count": 5}
    assert [
        op.message.state
        for op in editor.stream.operations
        if isinstance(op, ModelLifecycleNotification)
        and isinstance(op.message, ModelUpdate)
    ] == [{"double": 10}]


@pytest.mark.parametrize(
    "output",
    [
        "mo.vstack([mo.ui.slider(0, 10)])",
        "mo.md(f'{mo.ui.slider(0, 10)}')",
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
            object_ids=[array[0]._id, form.element._id], values=[5, 7]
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


async def test_queued_chat_reply_cannot_update_replacement(
    editor: TestKernel,
) -> None:
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\nbot = mo.ui.chat(lambda messages: 'old')"
        )
    )
    bot = editor.kernel.globals["bot"]
    pending: list[CommandMessage] = []
    editor.kernel.enqueue_control_request = pending.append
    await bot._send_prompt(
        SendMessageRequest(
            messages=[ChatMessage(role="user", content="hi", id="u")],
            config=ChatModelConfig(),
            request_id="turn",
        )
    )
    await bot._in_flight["turn"]
    [completion] = pending
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\nbot = mo.ui.chat(lambda messages: 'new')"
        )
    )
    replacement = editor.kernel.globals["bot"]
    assert replacement._id == bot._id
    assert replacement._random_id != bot._random_id
    await editor.kernel.handle_message(completion)
    assert replacement.value == []
    assert not any(
        isinstance(op, ModelPatchedNotification)
        for op in editor.stream.operations
    )


async def test_chat_clone_does_not_inherit_running_prompt(
    editor: TestKernel,
) -> None:
    await editor.kernel.handle_message(
        command(
            "import asyncio, marimo as mo\n"
            "started = asyncio.Event()\n"
            "resume = asyncio.Event()\n"
            "async def reply(messages):\n"
            "    started.set()\n"
            "    await resume.wait()\n"
            "    return 'done'\n"
            "bot = mo.ui.chat(reply)"
        )
    )
    bot = editor.kernel.globals["bot"]
    await bot._send_prompt(
        SendMessageRequest(
            messages=[ChatMessage(role="user", content="hi", id="u")],
            config=ChatModelConfig(),
            request_id="turn",
        )
    )
    task = bot._in_flight["turn"]
    try:
        await asyncio.wait_for(
            editor.kernel.globals["started"].wait(), timeout=5
        )
        await editor.kernel.handle_message(
            command("form = bot.form()\nform", cell="wrap")
        )
        clone = editor.kernel.globals["form"].element
        await clone._cancel_prompt(CancelPromptRequest(request_id="turn"))
    finally:
        editor.kernel.globals["resume"].set()
        await asyncio.wait_for(task, timeout=5)
    assert clone.value == []


@pytest.mark.parametrize("remove", [False, True])
async def test_cancel_chat_or_remove_model(
    editor: TestKernel,
    remove: bool,
) -> None:
    await editor.kernel.handle_message(
        command(
            "import asyncio, marimo as mo\n"
            "started = asyncio.Event()\n"
            "async def reply(messages):\n"
            "    yield 'partial'\n"
            "    started.set()\n"
            "    await asyncio.Event().wait()\n"
            "bot = mo.ui.chat(reply)"
        )
    )
    bot = editor.kernel.globals["bot"]
    await bot._send_prompt(
        SendMessageRequest(
            messages=[ChatMessage(role="user", content="hi", id="u")],
            config=ChatModelConfig(),
            request_id="turn",
        )
    )
    await asyncio.wait_for(editor.kernel.globals["started"].wait(), timeout=5)
    await bot._cancel_prompt(CancelPromptRequest(request_id="other"))
    task = bot._in_flight["turn"]
    assert not task.done()
    if remove:
        await editor.kernel.handle_message(command("42"))
    else:
        await bot._cancel_prompt(CancelPromptRequest(request_id="turn"))
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=5)
    events = [
        op.message.content
        for op in editor.stream.operations
        if isinstance(op, ModelPostedNotification)
    ]
    cancelled = {"type": "finish", "message_id": "turn", "status": "cancelled"}
    if remove:
        assert cancelled not in events
    else:
        assert events[-1] == cancelled
    assert bot.value == []
    assert not any(
        isinstance(op, ModelPatchedNotification)
        for op in editor.stream.operations
    )


async def test_rich_chat_reply_survives_history_edits(
    editor: TestKernel,
) -> None:
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\n"
            "rich = mo.md('**reply**')\n"
            "bot = mo.ui.chat(lambda messages: rich)"
        )
    )
    bot = editor.kernel.globals["bot"]
    await bot._send_prompt(
        SendMessageRequest(
            messages=[ChatMessage(role="user", content="hi", id="u")],
            config=ChatModelConfig(),
            request_id="turn",
        )
    )
    await bot._in_flight["turn"]
    saved = bot._chat_history[-1]
    await write_model(
        editor,
        bot._random_id,
        {
            "value": {
                "messages": [
                    {
                        "id": saved.id,
                        "role": "assistant",
                        "content": "reply",
                        "parts": [{"type": "text", "text": "reply"}],
                    }
                ]
            }
        },
    )
    assert len(bot.value) == 1
    assert bot.value[0].content is editor.kernel.globals["rich"]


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


async def test_table_rpc_binds_each_instance_and_clone(
    editor: TestKernel,
) -> None:
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\n"
            "a = mo.ui.table([{'fruit': 'apple'}])\n"
            "b = mo.ui.table([{'fruit': 'banana'}])\n"
            "clone = a._clone()\n"
            "clone._manager.data[0]['fruit'] = 'cherry'"
        )
    )
    registry = editor.ctx.function_registry
    model_ids = []
    for name, fruit in (("a", "apple"), ("b", "banana"), ("clone", "cherry")):
        model_id = editor.kernel.globals[name]._random_id
        model_ids.append(model_id)
        assert registry.get_function(model_id, "download_as") is not None

        await editor.kernel.handle_message(
            CallModelCommand(
                call_id=name,
                model_id=model_id,
                function="search",
                args={"page_number": 0, "page_size": 1, "query": fruit},
                request=None,
            )
        )
        [reply] = [
            op
            for op in editor.stream.operations
            if isinstance(op, ModelCallResultNotification)
            and op.call_id == name
        ]
        assert reply.error is None
        assert isinstance(reply.result, dict)
        data = reply.result["data"]
        assert isinstance(data, str)
        assert msgspec.json.decode(data) == [{"fruit": fruit}]

    await editor.kernel.handle_message(
        InvokeFunctionCommand(
            function_call_id=RequestId("legacy"),
            namespace=editor.kernel.globals["clone"]._id,
            function_name="search",
            args={"page_number": 0, "page_size": 1, "query": "cherry"},
        )
    )
    [legacy] = [
        op
        for op in editor.stream.operations
        if isinstance(op, FunctionCallResultNotification)
        and op.function_call_id == "legacy"
    ]
    assert legacy.status.code == "ok"
    assert isinstance(legacy.return_value, dict)
    assert msgspec.json.decode(legacy.return_value["data"]) == [
        {"fruit": "cherry"}
    ]
    await editor.kernel.handle_message(command("42"))
    for model_id in model_ids:
        assert registry.get_function(model_id, "search") is None
        assert registry.get_function(model_id, "download_as") is None


@pytest.mark.parametrize(
    ("container", "key"),
    [
        ("t.form()", None),
        ("mo.ui.array([t])", 0),
        ("mo.ui.dictionary({'fruit': t})", "fruit"),
        ("mo.md('{fruit}').batch(fruit=t)", "fruit"),
    ],
)
async def test_parent_selects_source_row_after_clone_search(
    editor: TestKernel, container: str, key: str | int | None
) -> None:
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\n"
            "t = mo.ui.table(['apple', 'pear'])\n"
            f"parent = {container}\n"
            "parent"
        )
    )
    parent = editor.kernel.globals["parent"]
    clone = parent.element if key is None else parent[key]
    assert clone._random_id != editor.kernel.globals["t"]._random_id
    await editor.kernel.handle_message(
        CallModelCommand(
            call_id="filter",
            model_id=clone._random_id,
            function="search",
            args={"page_number": 0, "page_size": 1, "query": "pear"},
            request=None,
        )
    )
    [page] = [
        op
        for op in editor.stream.operations
        if isinstance(op, ModelCallResultNotification)
    ]
    assert isinstance(page.result, dict)
    assert page.result["row_ids"] == [1]
    reply = await write_model(editor, clone._random_id, {"value": ["1"]})
    assert isinstance(reply.result, str)
    assert clone.value == []

    await editor.kernel.handle_message(
        UpdateUIElementCommand(
            object_ids=[parent._id],
            values=[["1"] if key is None else {str(key): ["1"]}],
        )
    )
    assert (parent.value if key is None else parent.value[key]) == ["pear"]
    assert editor.kernel.globals["t"].value == []
    [patch] = [
        op.patch
        for op in editor.stream.operations
        if isinstance(op, ModelPatchedNotification)
    ]
    assert (patch.id, patch.state) == (clone._random_id, {"value": ["1"]})


@pytest.mark.parametrize(
    ("selection", "value"),
    [
        (None, ["0"]),
        ("single", [0, 1]),
        ("multi", [-1]),
        ("multi", ["bad-id"]),
        ("multi", ["2"]),
        ("multi", [0, "0"]),
        ("multi", [{"rowId": "0", "columnName": "fruit"}]),
        ("single-cell", ["0"]),
        ("multi-cell", [{"rowId": "0", "columnName": "missing"}]),
        ("multi-cell", [{"rowId": "0", "columnName": "fruit"}] * 2),
    ],
)
async def test_invalid_selection_preserves_table(
    editor: TestKernel, selection: str | None, value: protocol.JsonValue
) -> None:
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\n"
            "t = mo.ui.table([{'fruit': 'pear'}, {'fruit': 'apple'}], "
            f"selection={selection!r})"
        )
    )
    table = editor.kernel.globals["t"]
    reply = await write_model(editor, table._random_id, {"value": value})
    assert isinstance(reply.result, str)
    assert table._value_frontend == []


async def test_table_cell_selection_uses_source_ids(
    editor: TestKernel,
) -> None:
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\n"
            "t = mo.ui.table({'fruit': ['pear', 'apple'], 'count': [3, 5]}, selection='multi-cell', "
            "hover_template=lambda row, col, value: f'{row} {value}')"
        )
    )
    table = editor.kernel.globals["t"]
    await editor.kernel.handle_message(
        CallModelCommand(
            call_id="filter",
            model_id=table._random_id,
            function="search",
            args={"page_number": 0, "page_size": 1, "query": "apple"},
            request=None,
        )
    )
    [page] = [
        op
        for op in editor.stream.operations
        if isinstance(op, ModelCallResultNotification)
    ]
    assert isinstance(page.result, dict)
    assert page.result["row_ids"] == [1]
    assert page.result["cell_hover_texts"] == {
        "1": {"fruit": "1 apple", "count": "1 5"}
    }
    state: dict[str, protocol.JsonValue] = {
        "value": [
            {"rowId": "0", "columnName": "fruit"},
            {"rowId": "0", "columnName": "count"},
        ]
    }
    reply = await write_model(editor, table._random_id, state)
    assert reply.result == state
    assert [cell.value for cell in table.value] == ["pear", 3]


async def test_table_follow_up_calls_use_the_requesting_view(
    editor: TestKernel,
) -> None:
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\n"
            "t = mo.ui.table([{'fruit': 'pear'}, {'fruit': 'apple'}])"
        )
    )
    table = editor.kernel.globals["t"]
    for fruit in ("apple", "pear"):
        await editor.kernel.handle_message(
            InvokeFunctionCommand(
                function_call_id=RequestId(fruit),
                namespace=table._id,
                function_name="calculate_top_k_rows",
                args={
                    "column": "fruit",
                    "k": 1,
                    "search": {
                        "page_number": 0,
                        "page_size": 1,
                        "query": fruit,
                    },
                },
            )
        )
    assert [
        op.return_value
        for op in editor.stream.operations
        if isinstance(op, FunctionCallResultNotification)
    ] == [{"data": [["apple", 1]]}, {"data": [["pear", 1]]}]
