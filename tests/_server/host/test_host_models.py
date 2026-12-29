# Copyright 2026 Marimo. All rights reserved.
"""Widget interactions through a live host and kernel."""

from __future__ import annotations

import asyncio
import queue
from typing import TYPE_CHECKING, Any

import msgspec
import pytest

from marimo._core import protocol
from marimo._plugins.ui._contracts.chat import ChatState
from marimo._plugins.ui._contracts.table import TABLE_CONTRACT
from marimo._server.host.handover import Handover, Turn
from marimo._session.extensions.extensions import QueueExtension
from tests._server.host.drive import finished, wait_for
from tests._server.host.live import key
from tests._server.host.staleness import read_events
from tests._server.host.test_host_staleness import client

if TYPE_CHECKING:
    from pathlib import Path

    from tests._server.host.drive import Response
    from tests._server.host.test_host_staleness import Client


def published_models(records: list[dict[str, Any]]) -> list[protocol.Model]:
    return [
        msgspec.convert(r["data"]["model"], type=protocol.Model)
        for r in records
        if r.get("event") == "model"
    ]


def only_model(records: list[dict[str, Any]]) -> protocol.Model:
    [model] = published_models(records)
    return model


async def write(
    c: Client, model: protocol.Model, token: str, value: protocol.JsonValue
) -> Response:
    return await patch_model(c, model, token, {"state": {"value": value}})


async def patch_model(
    c: Client, model: protocol.Model, token: str, payload: dict[str, object]
) -> Response:
    return await finished(
        c.app,
        "PATCH",
        f"/notebooks/{c.notebook_id}/models/{model.id}",
        headers=key(token),
        body=msgspec.json.encode(payload),
    )


async def test_anywidget_views_share_a_comm_and_children_close_independently(
    tmp_path: Path,
) -> None:
    if not hasattr(pytest.importorskip("anywidget"), "AnyWidget"):
        pytest.skip("Requires the ipywidgets-based AnyWidget API")

    async with client(
        tmp_path,
        on_cell_change="lazy",
        widgets=(
            "import anywidget, traitlets\n"
            "import marimo as mo\n"
            "class Counter(anywidget.AnyWidget):\n"
            "    _esm = 'export default {}'\n"
            "    count = traitlets.Int().tag(sync=True)\n"
            "    child = traitlets.Unicode().tag(sync=True)\n"
            "child = Counter(count=2)\n"
            "raw = Counter(child='anywidget:' + child.model_id)\n"
            "wrapped = mo.ui.anywidget(raw)\n"
            "mo.hstack([raw, wrapped])"
        ),
    ) as c:
        await c.run("widgets")
        child, parent = [
            model
            for model in published_models(c.events.records)
            if "count" in model.state
        ]
        assert parent.contract == child.contract == "anywidget.v1"
        assert parent.state["child"] == f"anywidget:{child.id}"
        assert "_esm" not in parent.state
        assert parent.config["esm_spec"] is not None
        [output] = [
            r["data"]["output"]["media"]["data"]
            for r in c.events.records
            if r.get("event") == "output"
        ]
        assert output.count(f"data-model-id='&quot;{parent.id}&quot;'") == 2

        await c.run(code="raw.count = 7\nchild.close()")
        assert [
            r["data"]["patch"]
            for r in c.events.records
            if r.get("event") == "model.patched"
        ] == [{"id": parent.id, "version": 2, "state": {"count": 7}}]
        fresh = published_models(await read_events(c.app, c.notebook_id))
        assert [m for m in fresh if "count" in m.state] == [
            msgspec.structs.replace(
                parent, version=2, state={**parent.state, "count": 7}
            )
        ]

        await c.run("widgets")
        assert [
            r["data"]["id"]
            for r in c.events.records
            if r.get("event") == "model.removed"
            and r["data"]["id"] in (parent.id, child.id)
        ] == [child.id, parent.id]


async def test_anywidget_confirms_normalized_traits_and_reruns_once(
    tmp_path: Path,
) -> None:
    if not hasattr(pytest.importorskip("anywidget"), "AnyWidget"):
        pytest.skip("Requires the ipywidgets-based AnyWidget API")
    async with client(
        tmp_path,
        on_cell_change="autorun",
        widget=(
            "import anywidget, traitlets, marimo as mo\n"
            "class Counter(anywidget.AnyWidget):\n"
            "    _esm = 'export default {}'\n"
            "    count = traitlets.Int().tag(sync=True)\n"
            "    @traitlets.validate('count')\n"
            "    def clamp(self, proposal):\n"
            "        return min(10, proposal['value'])\n"
            "seen, runs = [], []\n"
            "raw = Counter()\n"
            "raw.observe(lambda e: seen.append(e.new), names='count')\n"
            "a, b = mo.ui.anywidget(raw), mo.ui.anywidget(raw)\n"
            "mo.hstack([raw, a, b])"
        ),
        reader="runs.append((a.count, b.value['count']))",
    ) as c:
        await c.run("widget", "reader")
        [model] = [
            m for m in published_models(c.events.records) if "count" in m.state
        ]
        path = f"/notebooks/{c.notebook_id}/models/{model.id}"
        for field in ("_esm", "_css", "unknown"):
            invalid = await finished(
                c.app,
                "PATCH",
                path,
                headers=key(field),
                body=msgspec.json.encode({"state": {"count": 4, field: "x"}}),
            )
            assert invalid.status == 400
        for token, count, changed in (
            ("clamp", 15, True),
            ("repeat", 10, False),
        ):
            reply = await finished(
                c.app,
                "PATCH",
                path,
                headers=key(token),
                body=msgspec.json.encode({"state": {"count": count}}),
            )
            assert reply.json() == {
                "state": {"count": 10},
                "version": 2,
                "patched": changed,
            }
        assert await c.printed("print(seen, runs)") == [
            "[10] [(0, 0), (10, 10)]"
        ]
        assert [
            r["data"]["request_id"]
            for r in c.events.records
            if r.get("event") == "model.patched"
        ] == ["clamp"]


async def test_observer_patch_carries_request_even_without_a_run(
    tmp_path: Path,
) -> None:
    if not hasattr(pytest.importorskip("anywidget"), "AnyWidget"):
        pytest.skip("Requires the ipywidgets-based AnyWidget API")

    async with client(
        tmp_path,
        on_cell_change="autorun",
        widget="""import anywidget, traitlets
class Counter(anywidget.AnyWidget):
    _esm = 'export default {}'
    count = traitlets.Int().tag(sync=True)
    double = traitlets.Int().tag(sync=True)
    @traitlets.observe('count')
    def update(self, change):
        self.double = change.new * 2
counter = Counter()
counter""",
    ) as c:
        await c.run("widget")
        [model] = [
            m for m in published_models(c.events.records) if "count" in m.state
        ]
        response = await patch_model(
            c, model, "increment", {"state": {"count": 2}}
        )
        assert response.status == 200
        assert [
            (r["data"]["request_id"], r["data"]["patch"]["state"])
            for r in c.events.records
            if r.get("event") == "model.patched"
        ] == [("increment", {"double": 4}), ("increment", {"count": 2})]


async def test_anywidget_recovers_after_observer_failure(
    tmp_path: Path,
) -> None:
    if not hasattr(pytest.importorskip("anywidget"), "AnyWidget"):
        pytest.skip("Requires the ipywidgets-based AnyWidget API")
    async with client(
        tmp_path,
        on_cell_change="autorun",
        widget="""import anywidget, traitlets, marimo as mo
class Image(anywidget.AnyWidget):
    _esm = 'export default {}'
    count = traitlets.Int().tag(sync=True)
    pixels = traitlets.Bytes(b'a').tag(sync=True)
    status = traitlets.Unicode('ready').tag(sync=True)
    @traitlets.observe('count')
    def fail(self, change):
        if change.new == 1:
            self.status = 'failed'
            raise ValueError('observer failed')
image = Image()
wrapped = mo.ui.anywidget(image)
runs = []
wrapped""",
        reader="runs.append(wrapped.count)",
    ) as c:
        await c.run("widget", "reader")
        [model] = [
            m for m in published_models(c.events.records) if "count" in m.state
        ]
        rejected = await patch_model(
            c, model, "reject", {"state": {"count": "bad"}}
        )
        assert rejected.status == 400
        assert "model.patched" not in c.events.names()

        payload: dict[str, object] = {
            "state": {"count": 1},
            "buffer_paths": [["pixels"]],
            "buffers": ["Yg=="],
        }
        response = await patch_model(c, model, "mutate", payload)
        assert response.status == 400
        assert "observer failed" in response.json()["detail"]
        assert await c.printed("print(image.count, image.pixels, runs)") == [
            "1 b'b' [0, 1]"
        ]
        assert [
            r["data"]["patch"]
            for r in c.events.records
            if r.get("event") == "model.patched"
        ] == [
            {"id": model.id, "version": 2, "state": {"status": "failed"}},
            {"id": model.id, "version": 3, **payload},
        ]
        [fresh] = [
            m
            for m in published_models(await read_events(c.app, c.notebook_id))
            if m.id == model.id
        ]
        assert fresh.state == {**model.state, "count": 1, "status": "failed"}
        assert fresh.buffers == ("Yg==",)
        assert fresh.buffer_paths == (("pixels",),)
        retry = await patch_model(c, model, "retry", payload)
        assert retry.json() == {**payload, "version": 3, "patched": False}
        updated = await patch_model(
            c, model, "update", {"state": {"count": 2}}
        )
        assert updated.status == 200
        assert await c.printed("print(runs)") == ["[0, 1, 2]"]


async def test_descriptor_failure_preserves_partial_state_or_withdraws_it(
    tmp_path: Path,
) -> None:
    pytest.importorskip("comm")
    async with client(
        tmp_path,
        on_cell_change="lazy",
        widget="""import comm
state = {"_model_module": "anywidget", "count": 0, "label": "original"}
channel = comm.create_comm(target_name="jupyter.widget", data={"state": state})
def handle(msg):
    data = msg["content"]["data"]
    if data["method"] == "request_state":
        if state["count"] == 2:
            raise RuntimeError("cannot read")
        channel.send({"state": state})
        return
    state["count"] = data["state"]["count"]
    channel.send({"state": {"count": state["count"]}})
    raise ValueError("setter failed")
channel.on_msg(handle)""",
    ) as c:
        await c.run("widget")
        model = only_model(c.events.records)

        async def fail(count: int) -> None:
            response = await patch_model(
                c,
                model,
                f"fail-{count}",
                {"state": {"count": count, "label": "ignored"}},
            )
            assert response.status == 400
            assert "setter failed" in response.json()["detail"]

        await fail(1)
        fresh = only_model(await read_events(c.app, c.notebook_id))
        assert fresh.state == {**model.state, "count": 1}
        await fail(2)
        await wait_for(
            c.events, lambda events: "model.removed" in events.names()
        )
        assert not published_models(await read_events(c.app, c.notebook_id))
        assert [
            r["data"]["patch"]["state"]
            for r in c.events.records
            if r.get("event") == "model.patched"
        ] == [{"count": 1}]


async def test_descriptor_rejects_unknown_keys_and_withdraws_unreadable_model(
    tmp_path: Path,
) -> None:
    pytest.importorskip("comm")
    async with client(
        tmp_path,
        on_cell_change="lazy",
        widget="""import comm
state = {"_model_module": "anywidget", "count": 0}
channel = comm.create_comm(
    target_name="jupyter.widget", comm_id="group/counter", data={"state": state}
)
def handle(msg):
    data = msg["content"]["data"]
    if data["method"] == "update":
        state.update(data["state"])
    else:
        channel.send({"state": state})
channel.on_msg(handle)""",
    ) as c:
        await c.run("widget")
        model = only_model(c.events.records)
        assert "/" not in model.id
        invalid = await patch_model(
            c, model, "invalid", {"state": {"unknown": 1}}
        )
        assert invalid.status == 400
        assert "Unknown widget trait" in invalid.json()["detail"]
        valid = await patch_model(c, model, "valid", {"state": {"count": 1}})
        assert valid.json()["state"] == {"count": 1}
        await c.run(
            code="def fail(msg):\n"
            "    raise RuntimeError('cannot read')\n"
            "channel.on_msg(fail)"
        )
        failed = await patch_model(c, model, "failed", {"state": {"count": 2}})
        assert failed.status == 400
        assert "cannot read" in failed.json()["detail"]
        await wait_for(
            c.events, lambda events: "model.removed" in events.names()
        )
        assert not published_models(await read_events(c.app, c.notebook_id))


async def test_anywidget_reruns_on_json_type_change(tmp_path: Path) -> None:
    if not hasattr(pytest.importorskip("anywidget"), "AnyWidget"):
        pytest.skip("Requires the ipywidgets-based AnyWidget API")
    async with client(
        tmp_path,
        on_cell_change="autorun",
        widget="""import anywidget, traitlets, marimo as mo
class Toggle(anywidget.AnyWidget):
    _esm = 'export default {}'
    value = traitlets.Any(True).tag(sync=True)
wrapped = mo.ui.anywidget(Toggle())
runs = []
wrapped""",
        reader="runs.append(type(wrapped.value['value']).__name__)",
    ) as c:
        await c.run("widget", "reader")
        [model] = [
            m for m in published_models(c.events.records) if "value" in m.state
        ]
        for token, changed in (("change", True), ("repeat", False)):
            reply = await write(c, model, token, 1)
            assert reply.json()["patched"] is changed
        assert await c.printed("print(runs)") == ["['bool', 'int']"]


async def test_message_waits_for_queue_admission_and_retries_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if not hasattr(pytest.importorskip("anywidget"), "AnyWidget"):
        pytest.skip("Requires the ipywidgets-based AnyWidget API")
    async with client(
        tmp_path,
        on_cell_change="lazy",
        widget="""import anywidget, traitlets
class Counter(anywidget.AnyWidget):
    _esm = 'export default {}'
    count = traitlets.Int().tag(sync=True)
raw = Counter()
seen = []
raw.on_msg(lambda widget, content, buffers: seen.append(content))
raw""",
    ) as c:
        await c.run("widget")
        [model] = [
            m for m in published_models(c.events.records) if "count" in m.state
        ]
        context = c.app.state.host_context
        notebook = await context.bridge.host.notebook(c.notebook_id)
        backend = notebook.backend
        handover: Handover = backend._handover

        async def send(token: str) -> Response:
            return await finished(
                c.app,
                "POST",
                f"/notebooks/{c.notebook_id}/models/{model.id}/messages",
                headers=key(token),
                body=b'{"content":"draw"}',
            )

        take = handover.take
        blocked = take()
        waiting = asyncio.Event()

        def take_turn() -> Turn:
            waiting.set()
            return take()

        with monkeypatch.context() as patch:
            patch.setattr(handover, "take", take_turn)
            pending = asyncio.create_task(send("draw"))
            try:
                await asyncio.wait_for(waiting.wait(), 2)
                assert not context.mutations.remembered("draw").task.done()
            finally:
                handover.finish(blocked)
            assert (await pending).status == 202
        assert (await send("draw")).status == 202
        assert await c.printed("print(seen)") == ["['draw']"]

        def full(_command: object) -> None:
            raise queue.Full

        with monkeypatch.context() as patch:
            manager = backend.session.extensions.get(
                QueueExtension
            ).queue_manager
            patch.setattr(manager, "put_control_request", full)
            assert (await send("retry")).status == 409
        assert (await send("retry")).status == 202
        assert await c.printed("print(seen)") == ["['draw', 'draw']"]


async def test_anywidget_binary_writes_survive_reload_and_messages_do_not(
    tmp_path: Path,
) -> None:
    if not hasattr(pytest.importorskip("anywidget"), "AnyWidget"):
        pytest.skip("Requires the ipywidgets-based AnyWidget API")
    async with client(
        tmp_path,
        on_cell_change="lazy",
        widget=(
            "import anywidget, traitlets\n"
            "class Image(anywidget.AnyWidget):\n"
            "    _esm = 'export default {}'\n"
            "    buffers = traitlets.Unicode('preview').tag(sync=True)\n"
            "    pixels = traitlets.Bytes(b'a').tag(sync=True)\n"
            "image = Image()\n"
            "def echo(widget, content, buffers):\n"
            "    widget.send(content, buffers=[widget.pixels, *buffers])\n"
            "image.on_msg(echo)\n"
            "image"
        ),
    ) as c:
        await c.run("widget")
        [model] = [
            m
            for m in published_models(c.events.records)
            if "buffers" in m.state
        ]
        assert model.state["buffers"] == "preview"
        assert model.buffers == ("YQ==",)
        path = f"/notebooks/{c.notebook_id}/models/{model.id}"
        for i, data in enumerate(("Yg==", "Yw==")):
            payload = {
                "state": {},
                "buffers": [data],
                "buffer_paths": [["pixels"]],
            }
            reply = await finished(
                c.app,
                "PATCH",
                path,
                headers=key(f"write-{i}"),
                body=msgspec.json.encode(payload),
            )
            assert reply.json() == {
                **payload,
                "version": i + 2,
                "patched": True,
            }
            sent = await finished(
                c.app,
                "POST",
                f"{path}/messages",
                headers=key(f"post-{i}"),
                body=b'{"content":"draw","buffers":["AQI="]}',
            )
            assert sent.status == 202
        await c.run(
            code="image.comm.send({'state': {'_esm': 'export default {x: 1}'}})"
        )
        assert [
            r["data"]["message"]
            for r in c.events.records
            if r.get("event") == "model.posted"
        ] == [
            {"id": model.id, "content": "draw", "buffers": [data, "AQI="]}
            for data in ("Yg==", "Yw==")
        ]
        snapshot = await read_events(c.app, c.notebook_id)
        assert not any(r.get("event") == "model.posted" for r in snapshot)
        assert not any(
            r.get("event") == "marimo"
            and r["data"]["marimo"]["op"] == "model-lifecycle"
            for r in [*c.events.records, *snapshot]
        )
        [current] = [m for m in published_models(snapshot) if m.id == model.id]
        assert current.buffers == ("Yw==",)
        assert current.buffer_paths == (("pixels",),)
        assert current.state == model.state


async def test_anywidget_hot_reload_keeps_traits_and_replaces_module(
    tmp_path: Path,
) -> None:
    pytest.importorskip("comm")
    async with client(
        tmp_path,
        on_cell_change="lazy",
        widget=(
            "import comm\n"
            "channel = comm.create_comm(target_name='jupyter.widget', data={"
            "'state': {'_model_module': 'anywidget', 'count': 1, "
            "'_esm': 'export default {}'}})"
        ),
    ) as c:
        await c.run("widget")
        before = only_model(c.events.records)
        await c.run(code="channel.send({'state': {'count': 2}})")
        await c.run(
            code="channel.send({'state': {'_esm': 'export default {x: 1}'}})"
        )
        after = only_model(await read_events(c.app, c.notebook_id))
        assert after.id == before.id
        assert after.config["esm_spec"] != before.config["esm_spec"]
        assert after.state == {"_model_module": "anywidget", "count": 2}


async def test_slider_write_reruns_dependents_with_the_selected_step(
    tmp_path: Path,
) -> None:
    async with client(
        tmp_path,
        on_cell_change="autorun",
        slider=(
            "import marimo as mo\n"
            "seen = []\n"
            "s = mo.ui.slider(steps=[1, 3, 6], value=3, on_change=seen.append)\n"
            "s"
        ),
        copy="s",
        reader="mo.Html(f'<b>{s.value} {seen}</b>')",
    ) as c:
        await c.run("slider", "copy", "reader")
        model = only_model(c.events.records)
        assert model.contract == "marimo.ui.slider.v1"
        assert model.config["steps"] == [1, 3, 6]
        assert model.state == {"value": 1}
        names = c.events.names()
        assert names.index("model") < names.index("output")
        outputs = [
            r["data"]["output"]["media"]["data"]
            for r in c.events.records
            if r.get("event") == "output"
        ]
        marker = f"data-model-id='{model.id}'"
        assert sum(marker in output for output in outputs) == 2

        assert (await write(c, model, "invalid", "abc")).status == 400
        assert (await write(c, model, "out-of-range", 3)).status == 400
        unchanged = await write(c, model, "unchanged", 1)
        assert unchanged.json() == {
            "state": {"value": 1},
            "version": 1,
            "patched": False,
        }
        assert only_model(await read_events(c.app, c.notebook_id)) == model

        response = await write(c, model, "move", 2)
        assert response.status == 200, response.body
        assert response.json() == {
            "state": {"value": 2},
            "version": 2,
            "patched": True,
        }
        await wait_for(
            c.events,
            lambda events: any(
                r.get("event") == "run"
                and r["data"].get("request_id") == "move"
                and r["data"]["run"]["state"]["status"] == "completed"
                for r in events.records
            ),
        )
        [patch] = [
            r["data"]
            for r in c.events.records
            if r.get("event") == "model.patched"
        ]
        assert patch["request_id"] == "move"
        assert patch["patch"] == {
            "id": model.id,
            "version": 2,
            "state": {"value": 2},
        }
        assert any(
            r.get("event") == "output"
            and r["data"].get("request_id") == "move"
            and r["data"]["output"]["media"]["data"] == "<b>6 [6]</b>"
            for r in c.events.records
        )
        fresh = only_model(await read_events(c.app, c.notebook_id))
        assert fresh == msgspec.structs.replace(
            model, version=2, state={"value": 2}
        )


async def test_a_stale_binding_keeps_a_model_alive_until_rebound(
    tmp_path: Path,
) -> None:
    async with client(
        tmp_path,
        on_cell_change="lazy",
        slider="import marimo as mo\ns = mo.ui.slider(0, 10)\ns",
        alias="alias = s",
        display="s",
    ) as c:
        await c.run("slider", "alias", "display")
        old = only_model(c.events.records)
        await c.run("slider")
        assert (await write(c, old, "move-old", 7)).status == 200
        await c.run(code="assert alias.value == 7 and s.value == 0")
        assert "model.removed" not in c.events.names()

        # The stale display still refers to the old slider.
        await c.run("alias")
        current = only_model(await read_events(c.app, c.notebook_id))
        assert current.id != old.id
        assert (await write(c, old, "stale", 5)).status == 404
        assert [
            r["data"]["id"]
            for r in c.events.records
            if r.get("event") == "model.removed"
        ] == [old.id]


async def test_an_output_keeps_an_unbound_slider_alive(tmp_path: Path) -> None:
    async with client(
        tmp_path,
        on_cell_change="autorun",
        output="import marimo as mo\nmo.ui.slider(0, 10, step=0.25)",
    ) as c:
        await c.run("output")
        model = only_model(c.events.records)
        response = await write(c, model, "move", 7.25)
        assert response.status == 200
        assert response.json() == {
            "state": {"value": 7.25},
            "version": 2,
            "patched": True,
        }
        await c.edit("output", "42")
        await c.run("output")
        assert (await write(c, model, "stale", 5)).status == 404


async def call(
    c: Client, model: protocol.Model, token: str, name: str, **args: Any
) -> Response:
    return await finished(
        c.app,
        "POST",
        f"/notebooks/{c.notebook_id}/models/{model.id}/calls/{name}",
        headers=key(token),
        body=msgspec.json.encode(args),
    )


@pytest.mark.parametrize("structured", [False, True])
async def test_chat_turn_and_fresh_snapshot(
    tmp_path: Path, structured: bool
) -> None:
    chunks: list[protocol.JsonValue] = (
        [
            {"type": "text-start", "id": "t"},
            {"type": "text-delta", "id": "t", "delta": "hello"},
            {"type": "text-end", "id": "t"},
        ]
        if structured
        else ["hel", "lo"]
    )
    async with client(
        tmp_path,
        on_cell_change="autorun",
        chat=(
            "import marimo as mo\n"
            "seen = []\n"
            "def reply(messages):\n"
            f"    yield from {chunks!r}\n"
            "chat = mo.ui.chat(reply, on_message=seen.append)\nchat"
        ),
        copy="chat",
        reader="count = len(chat.value)",
    ) as c:
        await c.run("chat", "copy", "reader")
        model = only_model(c.events.records)
        assert model.contract == "marimo.ui.chat.v1"
        assert model.state == {"value": {"messages": []}}
        prompt: dict[str, protocol.JsonValue] = {
            "id": "u",
            "role": "user",
            "content": "hi",
            "parts": [{"type": "text", "text": "hi"}],
        }
        response = await call(
            c,
            model,
            "send",
            "send_prompt",
            request_id="turn",
            messages=[prompt],
            config=model.config["config"],
        )
        assert response.status == 200, response.body
        assert response.json() is None
        await wait_for(
            c.events,
            lambda events: any(
                r.get("event") == "model.posted"
                and r["data"]["message"]["content"]["type"] == "finish"
                for r in events.records
            ),
        )
        posts = [
            r["data"]["message"]
            for r in c.events.records
            if r.get("event") == "model.posted"
        ]
        assert all(
            post["id"] == model.id and post["content"]["message_id"] == "turn"
            for post in posts
        )
        start, *body, end = [post["content"] for post in posts]
        assert start["type"] == "start"
        assert start["message"]["parts"] == prompt["parts"]
        assert end["status"] == ("client" if structured else "python")
        assert [
            part["content"]["delta"]
            for part in body
            if part["content"]["type"] == "text-delta"
        ] == (["hello"] if structured else ["hel", "lo"])
        if structured:
            assert only_model(await read_events(c.app, c.notebook_id)) == model
            value: protocol.JsonValue = {
                "reply_to": "turn",
                "messages": [
                    prompt,
                    {
                        "id": "a",
                        "role": "assistant",
                        "content": "hello",
                        "parts": [
                            {"type": "text", "text": "hello"},
                            {"type": "data-source", "data": {"page": 3}},
                        ],
                        "metadata": {"source": ["document"]},
                    },
                ],
            }
            stale = await write(
                c, model, "stale", {"reply_to": "old", "messages": []}
            )
            assert stale.status != 200
            response = await write(c, model, "save", value)
            assert response.status == 200, response.body
        await wait_for(
            c.events, lambda events: "model.patched" in events.names()
        )
        await c.run(
            code="assert count == 2 and len(seen) == 1 and seen[0][-1].content == 'hello'"
        )
        [patch] = [
            r["data"]["patch"]
            for r in c.events.records
            if r.get("event") == "model.patched"
        ]
        fresh = await read_events(c.app, c.notebook_id)
        assert not any(r.get("event") == "model.posted" for r in fresh)
        assert only_model(fresh).state == patch["state"]
        if structured:
            assert patch["state"]["value"] == value
        assert [m["content"] for m in patch["state"]["value"]["messages"]] == [
            "hi",
            "hello",
        ]


async def test_chat_stream_updates_only_the_form_draft(tmp_path: Path) -> None:
    async with client(
        tmp_path,
        on_cell_change="autorun",
        form=(
            "import marimo as mo\n"
            "form = mo.ui.chat(lambda messages: 'hello').form()\nform"
        ),
    ) as c:
        await c.run("form")
        model = only_model(c.events.records)
        response = await call(
            c,
            model,
            "send",
            "send_prompt",
            request_id="turn",
            messages=[
                {"id": "u", "role": "user", "content": "hi", "parts": []}
            ],
            config=model.config["config"],
        )
        assert response.status == 200, response.body
        await wait_for(
            c.events, lambda events: "model.patched" in events.names()
        )
        assert "model.posted" in c.events.names()
        await c.run(code="assert form.value is None")
        saved = only_model(await read_events(c.app, c.notebook_id))
        assert saved.id == model.id
        state = msgspec.convert(saved.state, type=ChatState)
        assert [m["content"] for m in state["value"]["messages"]] == [
            "hi",
            "hello",
        ]


async def test_chat_cancel_reaches_a_running_prompt(tmp_path: Path) -> None:
    async with client(
        tmp_path,
        on_cell_change="autorun",
        chat=(
            "import asyncio, marimo as mo\n"
            "async def reply(messages):\n"
            "    yield 'partial'\n"
            "    await asyncio.Event().wait()\n"
            "chat = mo.ui.chat(reply)\nchat"
        ),
    ) as c:
        await c.run("chat")
        model = only_model(c.events.records)
        response = await call(
            c,
            model,
            "send",
            "send_prompt",
            request_id="turn",
            messages=[
                {"id": "u", "role": "user", "content": "hi", "parts": []}
            ],
            config=model.config["config"],
        )
        assert response.status == 200, response.body
        await wait_for(
            c.events,
            lambda events: any(
                r.get("event") == "model.posted"
                and r["data"]["message"]["content"]["type"] == "chunk"
                for r in events.records
            ),
        )
        stop = await call(c, model, "stop", "cancel_prompt", request_id="turn")
        assert stop.status == 200, stop.body
        assert stop.json() is None
        await wait_for(
            c.events,
            lambda events: any(
                r.get("event") == "model.posted"
                and r["data"]["message"]["content"]
                == {
                    "type": "finish",
                    "message_id": "turn",
                    "status": "cancelled",
                }
                for r in events.records
            ),
        )
        assert "model.patched" not in c.events.names()


async def test_table_search_is_private_and_scoped_to_a_live_model(
    tmp_path: Path,
) -> None:
    async with client(
        tmp_path,
        on_cell_change="autorun",
        tables=(
            "import marimo as mo\n"
            "a = mo.ui.table([{'fruit': 'apple'}, {'fruit': 'pear'}])\n"
            "b = mo.ui.table([{'fruit': 'pineapple'}, {'fruit': 'lime'}])\n"
            "mo.vstack([a, b])"
        ),
    ) as c:
        await c.run("tables")
        models = [
            msgspec.convert(r["data"]["model"], type=protocol.Model)
            for r in c.events.records
            if r.get("event") == "model"
        ]
        assert len(models) == 2

        pages = []
        before = len(c.events.records)
        for model in models:
            assert model.contract == "marimo.ui.table.v1"
            response = await call(
                c,
                model,
                f"search-{model.id}",
                "search",
                page_number=0,
                page_size=10,
                query="apple",
            )
            assert response.status == 200, response.body
            assert response.json()["total_rows"] == 1
            [row] = msgspec.json.decode(response.json()["data"])
            pages.append(row["fruit"])
            data = model.config["data"]
            assert isinstance(data, str)
            assert row in msgspec.json.decode(data)
        assert sorted(pages) == ["apple", "pineapple"]
        assert not any(
            r.get("event", "").startswith("model")
            for r in c.events.records[before:]
        )
        fresh = await read_events(c.app, c.notebook_id)
        assert {
            r["data"]["model"]["id"]: msgspec.convert(
                r["data"]["model"], type=protocol.Model
            )
            for r in fresh
            if r.get("event") == "model"
        } == {model.id: model for model in models}

        first = models[0]
        for name in ("_search", "_download", "unknown"):
            assert (await call(c, first, name, name)).status == 404
        assert (await call(c, first, "missing", "search")).status == 400
        for token, size in (("bool", True), ("bad-size", "private-marker")):
            invalid = await call(
                c, first, token, "search", page_number=0, page_size=size
            )
            assert invalid.status == 400
        assert "private-marker" not in str(c.events.records[before:])
        assert "private-marker" not in str(
            await read_events(c.app, c.notebook_id)
        )
        await c.run("tables")
        assert (await call(c, first, "removed", "search")).status == 404


async def test_table_actions_are_private_and_use_the_callers_view(
    tmp_path: Path,
) -> None:
    async with client(
        tmp_path,
        on_cell_change="autorun",
        table=(
            "import marimo as mo\n"
            "t = mo.ui.table([{'fruit': 'apple'}, {'fruit': 'pear'}, "
            "{'fruit': 'pear'}], show_column_summaries=True)\n"
            "t"
        ),
    ) as c:
        await c.run("table")
        model = only_model(c.events.records)
        before = len(c.events.records)
        left = {"page_number": 0, "page_size": 1, "query": "pear"}
        right = {**left, "query": "apple"}
        await call(c, model, "right", "search", **right)

        async def action(name: str, **args: Any) -> dict[str, Any]:
            response = await call(c, model, name, name, **args)
            assert response.status == 200, response.body
            result = response.json()
            assert isinstance(result, dict)
            decoded: object = msgspec.convert(
                result, type=TABLE_CONTRACT.rpcs[name].result
            )
            assert msgspec.json.decode(msgspec.json.encode(decoded)) == result
            return result

        counts = await action(
            "calculate_top_k_rows", search=left, column="fruit", k=1
        )
        assert counts == {"data": [["pear", 2]]}
        size = await action("get_size_bytes", search=left)
        assert size["size_bytes"] > 0
        summaries = await action("get_column_summaries", search=left)
        preview = await action("preview_column", search=left, column="fruit")
        assert preview["stats"] == summaries["stats"]["fruit"]
        chart = await action("get_data_url", search=left)
        assert chart["data_url"]
        assert chart["format"] in ("csv", "arrow", "json")
        metadata = await action("get_export_metadata")
        assert metadata["geometry_columns"] == []
        export = await action(
            "download_as",
            search=left,
            format="csv",
            options={"separator": ";"},
        )
        assert export["url"]
        assert export["filename"].endswith(".csv")
        geo = await action("download_geojson", search=left, format="geojson")
        assert geo["code"] == "geometry_required"
        assert not any(
            r.get("event", "").startswith("model")
            for r in c.events.records[before:]
        )


async def test_two_table_views_share_selection_across_searches(
    tmp_path: Path,
) -> None:
    async with client(
        tmp_path,
        on_cell_change="autorun",
        table=(
            "import marimo as mo\n"
            "t = mo.ui.table(['apple', 'pear', 'peach'], page_size=1)\n"
            "t"
        ),
        copy="t",
        reader="mo.Html(f'<b>{t.value}</b>')",
    ) as c:
        await c.run("table", "copy", "reader")
        model = only_model(c.events.records)
        marker = f"data-model-id='{model.id}'"
        assert (
            sum(
                marker in r["data"]["output"]["media"]["data"]
                for r in c.events.records
                if r.get("event") == "output"
            )
            == 2
        )
        left = {
            "page_number": 0,
            "page_size": 1,
            "query": "pe",
            "sort": [{"by": "value", "descending": False}],
        }
        right = {"page_number": 0, "page_size": 1, "query": "apple"}
        first = await call(c, model, "left", "search", **left)
        second = await call(c, model, "right", "search", **right)
        assert first.json()["row_ids"] == [2]
        assert second.json()["row_ids"] == [0]
        rows = await call(c, model, "all-left", "get_row_ids", search=left)
        assert rows.json()["row_ids"] == [2, 1]
        unfiltered = await call(c, model, "all", "get_row_ids")
        assert unfiltered.json() == {
            "all_rows": True,
            "row_ids": [],
            "error": None,
        }
        assert not any(
            r.get("event") == "model.patched" for r in c.events.records
        )

        selected = await write(c, model, "select", first.json()["row_ids"])
        assert selected.json() == {
            "state": {"value": [2]},
            "version": 2,
            "patched": True,
        }
        await wait_for(
            c.events,
            lambda events: any(
                r.get("event") == "output"
                and r["data"].get("request_id") == "select"
                and "peach" in r["data"]["output"]["media"]["data"]
                for r in events.records
            ),
        )
        page = await call(c, model, "right-again", "search", **right)
        assert page.json() == second.json()
        assert only_model(await read_events(c.app, c.notebook_id)).state == {
            "value": [2]
        }
        assert [
            r["data"]["patch"]
            for r in c.events.records
            if r.get("event") == "model.patched"
        ] == [{"id": model.id, "version": 2, "state": {"value": [2]}}]


async def test_search_preserves_numeric_cell_styles(tmp_path: Path) -> None:
    async with client(
        tmp_path,
        on_cell_change="autorun",
        table=(
            "import marimo as mo\n"
            "from decimal import Decimal\n"
            "t = mo.ui.table([{'fruit': 'apple'}], "
            "style_cell=lambda *_: {'opacity': Decimal('0.5')})\n"
            "t"
        ),
    ) as c:
        await c.run("table")
        model = only_model(c.events.records)
        response = await call(
            c, model, "styles", "search", page_number=0, page_size=1
        )
        assert response.status == 200, response.body
        styles = model.config["cell-styles"]
        assert styles == {"0": {"fruit": {"opacity": 0.5}}}
        assert response.json()["cell_styles"] == styles


async def test_search_uses_the_live_instance_after_a_cell_rerun(
    tmp_path: Path,
) -> None:
    code = "import marimo as mo\nt = mo.ui.table([{'fruit': 'apple'}])"
    async with client(
        tmp_path,
        on_cell_change="lazy",
        table=code,
        alias="old = t",
    ) as c:
        await c.run("table", "alias")
        first = only_model(c.events.records)
        await c.edit("table", code.replace("apple", "pear"))
        await c.run("table")
        args = {"page_number": 0, "page_size": 1}
        result = await call(c, first, "old", "search", **args)
        assert result.status == 200, result.body
        assert msgspec.json.decode(result.json()["data"]) == [
            {"fruit": "apple"}
        ]

        await c.run("alias")
        assert (await call(c, first, "stale", "search", **args)).status == 404
        current = only_model(await read_events(c.app, c.notebook_id))
        result = await call(c, current, "new", "search", **args)
        assert result.status == 200, result.body
        assert msgspec.json.decode(result.json()["data"]) == [
            {"fruit": "pear"}
        ]
