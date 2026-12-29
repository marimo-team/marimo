# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import gc
import weakref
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
    ExecuteScratchpadCommand,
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
    assert [update.state for update in reply.observer_updates] == [
        {"double": 10}
    ]
    assert [
        op.message.state
        for op in editor.stream.operations
        if isinstance(op, ModelLifecycleNotification)
        and isinstance(op.message, ModelUpdate)
    ] == []


async def test_whole_state_echo_only_reruns_on_changed_sibling(
    editor: TestKernel,
) -> None:
    if not hasattr(pytest.importorskip("anywidget"), "AnyWidget"):
        pytest.skip("Requires the ipywidgets-based AnyWidget API")
    await editor.kernel.handle_message(
        command("""import anywidget, marimo as mo, traitlets
class Child(anywidget.AnyWidget):
    _esm = 'export default {}'
class Echo(anywidget.AnyWidget):
    _esm = 'export default {}'
    count = traitlets.Int().tag(sync=True)
    pixels = traitlets.Bytes(b'a').tag(sync=True)
    child = traitlets.Instance(Child).tag(sync=True)
    def set_state(self, state):
        if state["count"]:
            self.pixels = b'b'
        self.send_state()
counter = mo.ui.anywidget(Echo(child=Child()))
runs = []""")
    )
    await editor.kernel.handle_message(
        command("runs.append(counter.pixels)", "reader")
    )
    counter = editor.kernel.globals["counter"]
    for count in (0, 1, 1):
        editor.stream.messages.clear()
        reply = await write_model(
            editor, counter.widget.model_id, {"count": count}
        )
        assert reply.result == {"count": 0}
    assert editor.kernel.globals["runs"] == [b"a", b"b"]


async def test_anywidget_observer_resets_trigger_and_reruns_reader_once(
    editor: TestKernel,
) -> None:
    if not hasattr(pytest.importorskip("anywidget"), "AnyWidget"):
        pytest.skip("Requires the ipywidgets-based AnyWidget API")
    await editor.kernel.handle_message(
        command("""import anywidget, marimo as mo, traitlets
class Counter(anywidget.AnyWidget):
    _esm = 'export default {}'
    count = traitlets.Int().tag(sync=True)
    trigger = traitlets.Bool().tag(sync=True)
    @traitlets.observe('trigger')
    def increment(self, change):
        if change.new:
            self.count += 1
            self.trigger = False
counter = mo.ui.anywidget(Counter())
runs = []""")
    )
    await editor.kernel.handle_message(
        command("runs.append(counter.value['count'])", "reader")
    )
    counter = editor.kernel.globals["counter"]
    for trigger in (True, False):
        editor.stream.messages.clear()
        reply = await write_model(
            editor, counter.widget.model_id, {"trigger": trigger}
        )
        assert reply.result == {"trigger": False}
        assert editor.kernel.globals["runs"] == [0, 1]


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


async def search(
    editor: TestKernel, model_id: protocol.ModelId
) -> ModelCallResultNotification:
    return await call_model(
        editor, model_id, "search", {"page_number": 0, "page_size": 1}
    )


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


@pytest.mark.parametrize(
    "expr", ["mo.ui.table([1, 2])", "mo.ui.chat(lambda _: 'ok')"]
)
async def test_removed_widget_releases_callbacks(
    editor: TestKernel, expr: str
) -> None:
    run = editor.kernel.handle_message
    await run(command(f"import marimo as mo\nw = {expr}\nw"))
    ref = weakref.ref(editor.kernel.globals["w"])
    await run(command("pass"))
    gc.collect()
    assert ref() is None


async def test_model_call_uses_live_instance_after_stable_id_reuse(
    editor: TestKernel,
) -> None:
    kernel = editor.kernel
    kernel.reactive_execution_mode = "lazy"
    await kernel.handle_message(
        command("import marimo as mo\nt = mo.ui.table(['apple'])")
    )
    await kernel.handle_message(command("alias = t", "keep"))
    old = kernel.globals["alias"]
    await kernel.handle_message(
        command("import marimo as mo\nt = mo.ui.table(['pear'])")
    )
    new = kernel.globals["t"]
    assert new._id == old._id
    for table, fruit in ((old, "apple"), (new, "pear")):
        reply = await search(editor, table._random_id)
        assert isinstance(reply.result, dict)
        assert fruit in str(reply.result["data"])
    await kernel.handle_message(command("alias = t", "keep"))
    assert not (await search(editor, old._random_id)).found
    assert (await search(editor, new._random_id)).found


async def test_bound_form_owns_nested_table_rpcs(editor: TestKernel) -> None:
    run = editor.kernel.handle_message
    await run(
        command(
            "import marimo as mo\nparent = mo.ui.array([mo.ui.table([1,2])]).form()"
        )
    )
    table = editor.kernel.globals["parent"].element[0]
    assert (await search(editor, table._random_id)).found
    await run(command("42"))
    assert not (await search(editor, table._random_id)).found


async def test_copyable_anywidget_refreshes_its_bound_parent_once(
    editor: TestKernel,
) -> None:
    if not hasattr(pytest.importorskip("anywidget"), "AnyWidget"):
        pytest.skip("Requires the ipywidgets-based AnyWidget API")
    await editor.kernel.handle_message(
        command("""import marimo as mo, anywidget, traitlets
class Counter(anywidget.AnyWidget):
    _esm = 'export default {}'
    count = traitlets.Int().tag(sync=True)
    def __deepcopy__(self, memo):
        return Counter(count=self.count)
calls = []
parent = mo.ui.array([mo.ui.anywidget(Counter())], on_change=lambda v: calls.append(v[0]['count']))
alias = parent
form = mo.ui.anywidget(Counter()).form()""")
    )
    parent = editor.kernel.globals["parent"]
    form = editor.kernel.globals["form"]
    await editor.kernel.handle_message(
        command("seen = parent.value[0].get('count')", "reader")
    )
    await write_model(editor, parent[0].widget.model_id, {"count": 5})
    assert editor.kernel.globals["seen"] == 5
    assert editor.kernel.globals["calls"] == [5]
    editor.stream.messages.clear()
    await write_model(editor, form.element.widget.model_id, {"count": 6})
    assert form.value is None


async def test_anywidget_callback_error_does_not_interrupt_parent_refresh(
    editor: TestKernel,
) -> None:
    if not hasattr(pytest.importorskip("anywidget"), "AnyWidget"):
        pytest.skip("Requires the ipywidgets-based AnyWidget API")
    await editor.kernel.handle_message(
        command("""import marimo as mo, anywidget, traitlets
from marimo._runtime.context import get_context
class Counter(anywidget.AnyWidget):
    _esm = 'export default {}'
    count = traitlets.Int().tag(sync=True)
    def __deepcopy__(self, memo):
        return Counter(count=self.count)
    def set_state(self, state):
        writes.append(state)
        super().set_state(state)
writes, callbacks, runs = [], [], []
def fail(value):
    ctx = get_context().execution_context
    callbacks.append((ctx.cell_id, ctx.setting_element_value, value[0]['count']))
    raise ValueError('callback failed')
parent = mo.ui.dictionary(
    {'counters': mo.ui.array([mo.ui.anywidget(Counter())], on_change=fail)},
    on_change=lambda value: callbacks.append(value['counters'][0]['count']),
)
alias = parent['counters']""")
    )
    await editor.kernel.handle_message(
        command(
            "runs.append(parent.value['counters'][0].get('count'))", "reader"
        )
    )
    child = editor.kernel.globals["alias"][0]
    reply = await write_model(editor, child.widget.model_id, {"count": 5})
    assert reply.result == {"count": 5}
    assert editor.kernel.globals["writes"] == [{"count": 5}]
    assert editor.kernel.globals["callbacks"] == [("widget", True, 5), 5]
    assert editor.kernel.globals["runs"] == [None, 5]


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


@pytest.mark.parametrize("retained", [False, True])
async def test_queued_chat_reply_targets_only_its_live_instance(
    editor: TestKernel,
    retained: bool,
) -> None:
    editor.kernel.reactive_execution_mode = "lazy"
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\nbot = mo.ui.chat(lambda messages: 'old')"
        )
    )
    bot = editor.kernel.globals["bot"]
    if retained:
        await editor.kernel.handle_message(command("alias = bot", "alias"))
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
    assert [
        op.patch.id
        for op in editor.stream.operations
        if isinstance(op, ModelPatchedNotification)
    ] == ([bot._random_id] if retained else [])
    if retained:
        assert bot.value[-1].content == "old"


@pytest.mark.parametrize(
    ("output", "also_displayed"),
    [
        ("mo.ui.table([1])", False),
        ("mo.vstack([mo.ui.table([1])])", False),
        ("f'{mo.ui.table([1])}'", False),
        ("mo.vstack([mo.ui.table([1])])", True),
    ],
)
async def test_rich_turn_owns_table_until_history_is_cleared(
    editor: TestKernel,
    output: str,
    also_displayed: bool,
) -> None:
    await editor.kernel.handle_message(
        command(f"""import marimo as mo, asyncio
started, resume = asyncio.Event(), asyncio.Event()
async def reply(messages):
    result = {output}
    started.set()
    await resume.wait()
    return result
bot=mo.ui.chat(reply)""")
    )
    bot = editor.kernel.globals["bot"]
    pending: list[CommandMessage] = []
    editor.kernel.enqueue_control_request = pending.append
    args = SendMessageRequest(
        messages=[ChatMessage(role="user", content="hi", id="u")],
        config=ChatModelConfig(),
        request_id="turn",
    )
    await bot._send_prompt(args)
    task = bot._in_flight["turn"]
    await asyncio.wait_for(editor.kernel.globals["started"].wait(), timeout=5)
    try:
        await editor.kernel.handle_message(
            command("other=mo.ui.slider(0,10)", "other")
        )
        gc.collect()
        assert editor.kernel.globals["other"]._id.startswith("other-")
        args.request_id = "second"
        with pytest.raises(ValueError, match="busy"):
            await bot._send_prompt(args)
    finally:
        editor.kernel.globals["resume"].set()
        await task
    with pytest.raises(ValueError, match="busy"):
        await bot._send_prompt(args)
    (completion,) = pending
    await editor.kernel.handle_message(completion)
    assert bot.value[-1].id == "turn"
    [table_id] = [
        op.model.id
        for op in editor.stream.operations
        if isinstance(op, ModelPublishedNotification)
        and op.model.contract == "marimo.ui.table.v1"
    ]
    reply = await search(editor, table_id)
    assert reply.found
    assert reply.error is None
    if also_displayed:
        html = bot.value[-1].parts[0].text
        await editor.kernel.handle_message(
            command(f"mo.Html({html!r})", "view")
        )
    await write_model(editor, bot._random_id, {"value": {"messages": []}})
    if also_displayed:
        assert (await search(editor, table_id)).found
        await editor.kernel.handle_message(command("pass", "view"))
    assert not (await search(editor, table_id)).found


async def test_abandoned_structured_turn_releases_only_its_own_slot(
    editor: TestKernel,
) -> None:
    await editor.kernel.handle_message(
        command("""import marimo as mo
def reply(messages):
    yield {'type':'data-source','data':{'page':1}}
bot=mo.ui.chat(reply)""")
    )
    bot = editor.kernel.globals["bot"]
    args = SendMessageRequest(
        messages=[ChatMessage(role="user", content="hi", id="u")],
        config=ChatModelConfig(),
        request_id="first",
    )
    await bot._send_prompt(args)
    await bot._in_flight["first"]
    args.request_id = "second"
    with pytest.raises(ValueError, match="busy"):
        await bot._send_prompt(args)
    assert bot._client_timeout is not None
    bot._release_reply()
    await bot._send_prompt(args)
    await bot._in_flight["second"]
    await bot._cancel_prompt(CancelPromptRequest(request_id="first"))
    reply = await write_model(
        editor,
        bot._random_id,
        {"value": {"messages": [], "reply_to": "first"}},
    )
    assert isinstance(reply.result, str)
    assert bot._pending_reply == "second"
    await bot._cancel_prompt(CancelPromptRequest(request_id="second"))
    assert bot._pending_reply is None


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


async def test_chat_metadata_preserves_json_types(editor: TestKernel) -> None:
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\nbot = mo.ui.chat(lambda messages: 'ok')\nbot"
        )
    )
    model_id = editor.kernel.globals["bot"]._random_id
    for flag in (True, 1):
        editor.stream.messages.clear()
        message: dict[str, protocol.JsonValue] = {
            "id": "u",
            "role": "user",
            "content": "hi",
            "parts": [{"type": "text", "text": "hi"}],
            "metadata": {"flag": flag},
        }
        reply = await write_model(
            editor, model_id, {"value": {"messages": [message]}}
        )
        assert msgspec.json.encode(reply.result) == msgspec.json.encode(
            {"value": {"messages": [message]}}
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
    saved = bot._chat_history[-1]
    await editor.kernel.handle_message(pending[0])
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
    model_ids = []
    for name, fruit in (("a", "apple"), ("b", "banana"), ("clone", "cherry")):
        model_id = editor.kernel.globals[name]._random_id
        model_ids.append(model_id)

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
        assert not (await search(editor, model_id)).found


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


@pytest.mark.parametrize("indexed", [True, False])
async def test_lazy_selection_keeps_its_type_when_cleared(
    editor: TestKernel, indexed: bool
) -> None:
    pl = pytest.importorskip("polars")
    await editor.kernel.handle_message(
        command(
            "import marimo as mo, polars as pl\n"
            "source = pl.LazyFrame({'x': [1, 2]})"
            + (".with_row_index('_marimo_row_id')" if indexed else "")
            + "\nt = mo.ui.table(source)"
        )
    )
    table = editor.kernel.globals["t"]
    for ids, rows in [(None, []), (["1"], [{"x": 2}]), ([], [])]:
        if ids is not None:
            editor.stream.messages.clear()
            await write_model(editor, table._random_id, {"value": [*ids]})
        assert isinstance(table.value, pl.LazyFrame)
        selected = table.value.collect()
        assert selected.to_dicts() == rows
        assert selected.schema == {"x": pl.Int64}


async def test_indexed_lazy_page_skips_source_id_scan(
    editor: TestKernel,
) -> None:
    pytest.importorskip("polars")
    from unittest.mock import patch

    from marimo._plugins.ui._contracts.table import SearchTableArgs
    from marimo._plugins.ui._impl.tables.narwhals_table import (
        NarwhalsTableManager,
    )

    await editor.kernel.handle_message(
        command(
            "import marimo as mo, polars as pl\n"
            "source = pl.LazyFrame({'x': range(1000)}).with_row_index('_marimo_row_id')\n"
            "t = mo.ui.table.lazy(source, page_size=3)"
        )
    )
    with patch.object(NarwhalsTableManager, "get_source_ids") as ids:
        page = editor.kernel.globals["t"]._search(
            SearchTableArgs(page_size=3, page_number=1)
        )
    ids.assert_not_called()
    assert [row["x"] for row in msgspec.json.decode(page.data)] == [3, 4, 5]
    assert page.row_ids is None


@pytest.mark.parametrize("lazy", [True, False])
async def test_selection_preserves_source_identity(
    editor: TestKernel, lazy: bool
) -> None:
    pytest.importorskip("polars")
    from marimo._plugins.ui._contracts.table import (
        SearchTableArgs,
        TableViewArgs,
    )

    source = (
        "df.lazy()"
        if lazy
        else "df.with_columns(pl.Series('_marimo_row_id', [2,4]))"
    )
    await editor.kernel.handle_message(
        command(f"""import marimo as mo, polars as pl
df=pl.DataFrame({{'fruit':['apple','pear']}})
source={source}
changes=[]
t=mo.ui.table(source, initial_selection=[{0 if lazy else 2}], on_change=changes.append)
""")
    )
    table = editor.kernel.globals["t"]
    assert table.data is editor.kernel.globals["source"]
    assert type(table.value) is type(table.data)
    initial = table.value.collect() if lazy else table.value
    assert initial.to_dicts() == [{"fruit": "apple"}]
    rid = 1 if lazy else 4
    view = TableViewArgs(
        search=SearchTableArgs(page_number=0, page_size=1, query="pear")
    )
    assert table._get_row_ids(view).row_ids == [rid]
    if not lazy:
        assert table._get_row_ids(TableViewArgs()).row_ids == [2, 4]
        assert isinstance(
            (
                await write_model(editor, table._random_id, {"value": ["0"]})
            ).result,
            str,
        )
    editor.stream.messages.clear()
    state: dict[str, protocol.JsonValue] = {"value": [str(rid)]}
    assert (await write_model(editor, table._random_id, state)).result == state
    [selected] = editor.kernel.globals["changes"]
    for value in (table.value, selected):
        assert type(value) is type(table.data)
        rows = value.collect() if lazy else value
        assert rows.to_dicts() == [{"fruit": "pear"}]


@pytest.mark.parametrize(
    ("backend", "source"),
    [
        (
            "duckdb",
            "duckdb.sql('SELECT * FROM (VALUES (3),(1),(2),(0)) t(x)')",
        ),
        ("ibis", "ibis.memtable({'x': [3, 1, 2, 0]})"),
    ],
)
async def test_sql_selection_across_views(
    editor: TestKernel, backend: str, source: str
) -> None:
    import json

    pytest.importorskip(backend)
    pytest.importorskip("pyarrow")
    from marimo._plugins.ui._contracts.table import (
        SearchTableArgs,
        SortArgs,
        TableViewArgs,
    )
    from marimo._plugins.ui._impl.dataframes.transforms.types import (
        FilterCondition,
        FilterGroup,
    )
    from marimo._plugins.ui._impl.tables.selection import INDEX_COLUMN_NAME

    await editor.kernel.handle_message(
        command(f"""import marimo as mo, {backend}
t = mo.ui.table({source}, hover_template=lambda row, col, value: str(value))
""")
    )
    table = editor.kernel.globals["t"]
    view = SearchTableArgs(
        page_number=1,
        page_size=1,
        filters=FilterGroup(
            type="group",
            operator="and",
            children=(
                FilterCondition(
                    type="condition", column_id="x", operator=">", value=0
                ),
            ),
        ),
        sort=[SortArgs(by="x", descending=False)],
    )
    page = table._search(view)
    [row] = json.loads(page.data)
    assert row == {"x": 2, INDEX_COLUMN_NAME: 2}
    assert page.cell_hover_texts == {"2": {"x": "2"}}
    table._search(SearchTableArgs(page_number=0, page_size=1, query="3"))
    assert table._get_row_ids(TableViewArgs(search=view)).row_ids == [1, 2, 0]
    state: dict[str, protocol.JsonValue] = {
        "value": [str(row[INDEX_COLUMN_NAME])]
    }
    assert (await write_model(editor, table._random_id, state)).result == state
    assert type(table.value) is type(table.data)
    assert (
        table.value.to_pyarrow()
        if backend == "ibis"
        else table.value.to_arrow_table()
    ).to_pylist() == [{"x": 2}]


async def test_sparse_cell_validates_requested_row(editor: TestKernel) -> None:
    await editor.kernel.handle_message(
        command("""import marimo as mo
t=mo.ui.table([{'a':1}]*1000+[{'late': None}],selection='multi-cell')""")
    )
    table = editor.kernel.globals["t"]
    for row, valid in [("0", False), ("1000", True)]:
        editor.stream.messages.clear()
        state: dict[str, protocol.JsonValue] = {
            "value": [{"rowId": row, "columnName": "late"}]
        }
        assert (
            (await write_model(editor, table._random_id, state)).result
            == state
        ) is valid
    assert table.value[0].value is None


@pytest.mark.parametrize("container", ["list", "tuple"])
async def test_table_cell_selection_uses_source_ids(
    editor: TestKernel,
    container: str,
) -> None:
    await editor.kernel.handle_message(
        command(
            "import marimo as mo\n"
            f"t = mo.ui.table({{'fruit': {container}(['pear', 'apple']), 'count': [3, 5]}}, selection='multi-cell', "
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
            {"rowId": "1", "columnName": "fruit"},
            {"rowId": "0", "columnName": "count"},
        ]
    }
    reply = await write_model(editor, table._random_id, state)
    assert reply.result == state
    assert [cell.value for cell in table.value] == ["apple", 3]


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
