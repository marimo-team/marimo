# Copyright 2026 Marimo. All rights reserved.
"""Widget availability and state on the notebook stream."""

from __future__ import annotations

import asyncio

import pytest
from msgspec import UNSET
from msgspec.structs import replace

from marimo._core import backend as be, protocol
from marimo._core.document import DocumentCell
from marimo._core.errors import Conflict, HostError, Invalid, NotFound
from marimo._core.host import Host
from marimo._core.notebook import Notebook
from marimo._core.result import Ok
from marimo._core.stream import RoutedEvent
from tests._core.conftest import (
    Clock,
    ScriptedBackend,
    adopt_runtime,
    current_model,
    finish,
    host_at,
    names,
    plan,
    request_ids,
    runtime_id_of,
    slider,
    subscribe_models,
)

SLIDER_VIEW = protocol.Media(
    mimetype="text/html",
    data='<marimo-ui-element object-id="slider"></marimo-ui-element>',
)


@pytest.fixture
def runtime(notebook: Notebook) -> protocol.RuntimeId:
    return adopt_runtime(notebook)


def test_model_precedes_output_on_live_snapshot_and_reset(
    host: Host, notebook: Notebook, runtime: protocol.RuntimeId
) -> None:
    run = notebook.run("s", request_id="show", request=None).unwrap()
    execution = plan(notebook, run, "e1")
    live: list[RoutedEvent] = []
    host.subscribe(live.append, notebook_id=notebook.id)
    report = be.ModelPublished(runtime, slider(), run_id=run.id)
    notebook.observe(report)
    notebook.observe(be.Displayed(execution, SLIDER_VIEW))
    assert names(live) == ["model", "output"]
    assert request_ids(live) == ["show", "show"]
    assert live[0].run_id is None

    report.model.state["value"] = 4
    notebook.observe(report)
    assert isinstance(live[0].event, protocol.ModelEvent)
    assert live[0].event.record == slider(3)
    finish(notebook, execution)
    notebook.observe(be.Done(run.id, "succeeded"))
    for cursor in (None, "unknown"):
        events = host.events(cursor, notebook_id=notebook.id)
        kinds = names(events)
        if cursor is not None:
            assert kinds[0] == "reset"
        assert kinds.index("model") < kinds.index("output")
        assert kinds[-1] == "ready"
        (model,) = [
            e.event for e in events if isinstance(e.event, protocol.ModelEvent)
        ]
        assert model.record == replace(slider(4), version=2)
        assert model.id is UNSET
        assert model.data.time is UNSET


@pytest.mark.parametrize("order", ["ABC", "ACB"])
def test_deleting_one_view_keeps_the_shared_model(
    order: str, host: Host, notebook: Notebook, runtime: protocol.RuntimeId
) -> None:
    cells = [
        DocumentCell(protocol.CellId("A"), "s = mo.ui.slider(0, 10)"),
        DocumentCell(protocol.CellId("B"), "s"),
        DocumentCell(protocol.CellId("C"), "s"),
    ]
    notebook.replace(cells, {})
    for cell in order:
        run = notebook.run(
            cells=[protocol.RequestedCell(id=protocol.CellId(cell))],
            request_id=cell,
            request=None,
        ).unwrap()
        execution = plan(notebook, run, f"e{cell}", cell)
        notebook.observe(be.ModelPublished(runtime, slider(), run_id=run.id))
        if cell != "A":
            notebook.observe(be.Displayed(execution, SLIDER_VIEW))
        finish(notebook, execution)
        notebook.observe(be.Done(run.id, "succeeded"))

    live: list[RoutedEvent] = []
    host.subscribe(live.append, notebook_id=notebook.id)
    notebook.replace(cells[:2], {})
    assert "execution.removed" in names(live)
    assert "model.removed" not in names(live)
    assert names(host.events(notebook_id=notebook.id, kinds={"model"})) == [
        "model",
        "ready",
    ]


def test_only_the_live_runtime_can_withdraw_a_model(
    host: Host, notebook: Notebook, runtime: protocol.RuntimeId
) -> None:
    model = slider()
    notebook.observe(be.ModelPublished(runtime, model))
    snapshot = host.events(notebook_id=notebook.id, kinds={"model"})
    assert names(snapshot) == ["model", "ready"]
    cursor = snapshot[-1].event.id
    assert isinstance(cursor, str)
    live = subscribe_models(host, notebook)
    notebook.observe(be.ModelRemoved(protocol.RuntimeId("old"), model.id))
    run = notebook.run("del s", request_id="withdraw", request=None).unwrap()
    report = be.ModelRemoved(runtime, model.id, run_id=run.id)
    notebook.observe(report)
    notebook.observe(report)
    assert names(live) == ["model.removed"]
    assert request_ids(live) == ["withdraw"]
    assert isinstance(live[0].event, protocol.ModelRemovedEvent)
    assert live[0].event.data.id == model.id
    replay = host.events(cursor, notebook_id=notebook.id, kinds={"model"})
    assert replay[:-1] == live
    assert names(host.events(notebook_id=notebook.id, kinds={"model"})) == [
        "ready"
    ]


def test_replayed_patches_match_the_snapshot_at_ready(
    host: Host, notebook: Notebook, runtime: protocol.RuntimeId
) -> None:
    run = notebook.run("s", request_id="edit", request=None).unwrap()
    model = slider()
    model.state["style"] = {"color": "red", "width": 2}
    notebook.observe(be.ModelPublished(runtime, model))
    initial, ready = host.events(notebook_id=notebook.id, kinds={"model"})
    assert isinstance(initial.event, protocol.ModelEvent)
    cursor = ready.event.id
    assert isinstance(cursor, str)

    live = subscribe_models(host, notebook)
    first = protocol.ModelPatch(id=model.id, state={"value": 4})
    style: dict[str, protocol.JsonValue] = {"color": "blue"}
    second = protocol.ModelPatch(
        id=model.id, state={"value": 4, "style": style}
    )
    notebook.observe(be.ModelPatched(runtime, first, run_id=run.id))
    notebook.observe(be.ModelPatched(runtime, second))
    assert names(live) == ["model.patched", "model.patched"]
    assert request_ids(live) == ["edit", UNSET]
    assert all(event.run_id is None for event in live)
    assert initial.event.record == model

    style["color"] = "green"
    replay = host.events(cursor, notebook_id=notebook.id, kinds={"model"})
    assert replay[:-1] == live
    state = initial.event.record.state.copy()
    for version, event, expected in zip(
        (2, 3),
        replay[:-1],
        [{"value": 4}, {"style": {"color": "blue"}}],
        strict=True,
    ):
        assert isinstance(event.event, protocol.ModelPatchedEvent)
        assert event.event.record.state == expected
        assert event.event.record.version == version
        state.update(event.event.record.state)

    for start in (None, "unknown"):
        snapshot = host.events(start, notebook_id=notebook.id, kinds={"model"})
        assert names(snapshot) == (["reset"] if start else []) + [
            "model",
            "ready",
        ]
        current = snapshot[-2].event
        assert isinstance(current, protocol.ModelEvent)
        assert (
            current.record.state
            == state
            == {"value": 4, "style": {"color": "blue"}}
        )
        assert current.record.version == 3
        assert snapshot[-1].event == replay[-1].event


def test_only_json_changes_advance_a_model_version(
    host: Host, notebook: Notebook, runtime: protocol.RuntimeId
) -> None:
    model = slider()
    model.state["nested"] = [{"n": 4}]
    notebook.observe(be.ModelPublished(runtime, model))
    live = subscribe_models(host, notebook)
    for value, version in ((4.0, 1), (1.0, 2), (1, 2), (True, 3)):
        notebook.observe(
            be.ModelPatched(
                runtime,
                protocol.ModelPatch(
                    id=model.id, state={"nested": [{"n": value}]}
                ),
            )
        )
        assert current_model(host, notebook).version == version
    assert names(live) == ["model.patched", "model.patched"]


def test_patch_requires_a_live_model_and_changed_json_values(
    host: Host, notebook: Notebook, runtime: protocol.RuntimeId
) -> None:
    model = slider()
    model.state["options"] = {"a": 1, "b": 2}
    patch = protocol.ModelPatch(
        id=model.id,
        state={"value": None, "label": None, "options": {"a": True, "b": 2}},
    )
    report = be.ModelPatched(runtime, patch)
    live = subscribe_models(host, notebook)
    notebook.observe(report)
    notebook.observe(be.ModelPublished(runtime, model))
    notebook.observe(be.ModelPatched(protocol.RuntimeId("old"), patch))
    assert names(live) == ["model"]
    notebook.observe(report)
    notebook.observe(report)
    notebook.observe(
        be.ModelPatched(
            runtime,
            protocol.ModelPatch(
                id=model.id, state={"options": {"b": 2, "a": True}}
            ),
        )
    )
    assert names(live) == ["model", "model.patched"]
    current = current_model(host, notebook)
    assert current.state == patch.state
    options = current.state["options"]
    assert isinstance(options, dict)
    assert options["a"] is True
    notebook.observe(be.ModelRemoved(runtime, model.id))
    notebook.observe(report)
    assert names(live)[2:] == ["model.removed"]


@pytest.mark.parametrize(
    ("original", "equivalent"), [("AQ==", "AR=="), ("AQI=", "AQJ=")]
)
async def test_buffer_equality_ignores_padding_bits(
    host: Host,
    notebook: Notebook,
    runtime: protocol.RuntimeId,
    original: str,
    equivalent: str,
) -> None:
    model = protocol.Model(
        id=protocol.ModelId("image"),
        contract="anywidget.v1",
        config={},
        state={},
        buffers=(protocol.Base64Buffer(original),),
        buffer_paths=(("pixels",),),
    )
    notebook.observe(be.ModelPublished(runtime, model))
    live = subscribe_models(host, notebook)
    for encoded, expected in [(equivalent, []), ("Ag==", ["model.patched"])]:
        notebook.observe(
            be.ModelPatched(
                runtime,
                protocol.ModelPatch(
                    id=model.id,
                    state={},
                    buffers=(protocol.Base64Buffer(encoded),),
                    buffer_paths=(("pixels",),),
                ),
            )
        )
        assert names(live) == expected


async def test_binary_write_replaces_fields_in_patches_and_snapshots(
    host: Host,
    notebook: Notebook,
    runtime: protocol.RuntimeId,
    backend: ScriptedBackend,
) -> None:
    first = protocol.Base64Buffer("AQID")
    second = protocol.Base64Buffer("BAUG")
    model = protocol.Model(
        id=protocol.ModelId("image"),
        contract="anywidget.v1",
        config={},
        state={"buffers": "preview", "pixels": None, "layers": [None]},
        buffers=(first, first),
        buffer_paths=(("layers", 0), ("mask",)),
    )
    notebook.observe(be.ModelPublished(runtime, model))
    live = subscribe_models(host, notebook)
    body = protocol.ModelWriteRequest(
        state={"buffers": "preview", "layers": [None]},
        buffer_paths=(("pixels",), ("layers", 0)),
        buffers=(first, second),
    )
    for changed in (True, False):
        response = asyncio.create_task(
            notebook.write_model(
                model.id, body, request_id="move", request=None
            )
        )
        write = await asyncio.wait_for(backend.writes.get(), 2)
        assert write.buffer_paths == body.buffer_paths
        assert write.buffers == body.buffers
        notebook.observe(
            be.ModelWriteResult(
                runtime,
                write.id,
                Ok(write.state),
                buffers=write.buffers,
                buffer_paths=write.buffer_paths,
            )
        )
        assert await response == protocol.ModelWriteResponse(
            state=body.state,
            patched=changed,
            version=2,
            buffers=body.buffers,
            buffer_paths=body.buffer_paths,
        )

    [event] = live
    assert isinstance(event.event, protocol.ModelPatchedEvent)
    assert event.event.record == protocol.ModelPatch(
        version=2,
        id=model.id,
        state={"layers": [None]},
        buffer_paths=body.buffer_paths,
        buffers=body.buffers,
    )
    current = current_model(host, notebook)
    assert current.state == body.state
    assert current.buffer_paths == (("mask",), ("pixels",), ("layers", 0))
    assert current.buffers == (first, first, second)

    binary_only = protocol.ModelPatch(
        id=model.id, state={}, buffer_paths=(("pixels",),), buffers=(second,)
    )
    notebook.observe(be.ModelPatched(runtime, binary_only))
    assert names(live) == ["model.patched", "model.patched"]
    assert isinstance(live[-1].event, protocol.ModelPatchedEvent)
    assert live[-1].event.record == replace(binary_only, version=3)
    current = current_model(host, notebook)
    assert current.state == body.state
    assert current.buffer_paths == (("mask",), ("layers", 0), ("pixels",))
    assert current.buffers == (first, second, second)

    notebook.observe(
        be.ModelPatched(
            runtime,
            protocol.ModelPatch(
                id=model.id, state={"pixels": None, "layers": []}
            ),
        )
    )
    current = current_model(host, notebook)
    assert current.state == {
        "buffers": "preview",
        "pixels": None,
        "layers": [],
    }
    assert current.buffer_paths == (("mask",),)
    assert current.buffers == (first,)


@pytest.mark.parametrize(
    "paths",
    [
        (),
        ((),),
        (("unknown", "pixels"),),
        (("layers", 1),),
        (("layers", "0"),),
        (("layers", 0), ("layers", 0)),
        (("occupied",),),
    ],
)
async def test_invalid_buffer_paths_never_reach_the_runtime(
    paths: tuple[tuple[str | int, ...], ...],
    notebook: Notebook,
    runtime: protocol.RuntimeId,
    backend: ScriptedBackend,
) -> None:
    model = slider()
    notebook.observe(be.ModelPublished(runtime, model))
    body = protocol.ModelWriteRequest(
        state={"layers": [None], "occupied": 3},
        buffers=(protocol.Base64Buffer("AQID"),) * max(1, len(paths)),
        buffer_paths=paths,
    )
    with pytest.raises(Invalid):
        await asyncio.wait_for(
            notebook.write_model(
                model.id, body, request_id="invalid", request=None
            ),
            2,
        )
    assert backend.writes.empty()


def test_malformed_binary_reports_leave_live_and_snapshot_state_intact(
    host: Host, notebook: Notebook, runtime: protocol.RuntimeId
) -> None:
    model = slider()
    notebook.observe(be.ModelPublished(runtime, model))
    live = subscribe_models(host, notebook)
    invalid = protocol.ModelPatch(
        id=model.id,
        state={"value": 7},
        buffer_paths=(("value",),),
        buffers=(protocol.Base64Buffer("AQID"),),
    )
    notebook.observe(be.ModelPatched(runtime, invalid))
    notebook.observe(
        be.ModelPublished(
            runtime,
            protocol.Model(
                id=model.id,
                contract=model.contract,
                config=model.config,
                state={},
                buffer_paths=(("missing", "child"),),
                buffers=invalid.buffers,
            ),
        )
    )
    assert live == []
    assert current_model(host, notebook) == model


def test_model_posts_replay_without_changing_snapshots(
    host: Host, notebook: Notebook, runtime: protocol.RuntimeId
) -> None:
    model = slider()
    notebook.observe(be.ModelPublished(runtime, model))
    initial, ready = host.events(notebook_id=notebook.id, kinds={"model"})
    cursor = ready.event.id
    assert isinstance(cursor, str)
    first = subscribe_models(host, notebook)
    second = subscribe_models(host, notebook)
    content: dict[str, protocol.JsonValue] = {"action": "highlight"}
    message = protocol.ModelPost(
        id=model.id, content=content, buffers=(protocol.Base64Buffer("AQID"),)
    )
    notebook.observe(be.ModelPosted(protocol.RuntimeId("old"), message))
    notebook.observe(be.ModelPosted(runtime, message))
    content["action"] = "changed"
    assert first == second
    assert names(first) == ["model.posted"]
    posted = first[0].event
    assert isinstance(posted, protocol.ModelPostedEvent)
    assert posted.data.message.content == {"action": "highlight"}
    assert posted.data.message.buffers == ("AQID",)
    assert posted.data.message.id == model.id
    assert posted.data.request_id is UNSET
    replay = host.events(cursor, notebook_id=notebook.id, kinds={"model"})
    assert replay[:-1] == first
    for start in (None, "expired"):
        snapshot = host.events(start, notebook_id=notebook.id, kinds={"model"})
        if start is not None:
            assert names(snapshot[:1]) == ["reset"]
            snapshot = snapshot[1:]
        assert snapshot == [initial, replay[-1]]
    notebook.observe(be.ModelRemoved(runtime, model.id))
    notebook.observe(be.ModelPosted(runtime, message))
    assert names(first) == ["model.posted", "model.removed"]


async def test_model_survives_scratch_expiry_until_runtime_stop() -> None:
    clock = Clock()
    host, notebook = await host_at(clock)
    runtime = runtime_id_of(notebook)
    run = notebook.run("s", request_id="show", request=None).unwrap()
    execution = plan(notebook, run, "scratch")
    report = be.ModelPublished(runtime, slider(), run_id=run.id)
    notebook.observe(report)
    finish(notebook, execution)
    notebook.observe(be.Done(run.id, "succeeded"))

    live = subscribe_models(host, notebook)
    clock.now = 10
    host.expire()
    snapshot = names(host.events(notebook_id=notebook.id))
    assert "execution" not in snapshot
    assert "model" in snapshot
    assert live == []

    notebook.stop(request_id="stop").unwrap()
    notebook.observe(be.Stopped(runtime))
    notebook.observe(report)
    new, _ = notebook.start()
    notebook.observe(be.Running(new.id))
    notebook.observe(report)
    assert names(live) == ["model.removed"]
    assert request_ids(live) == ["stop"]
    assert "model" not in names(host.events(notebook_id=notebook.id))


async def test_confirmed_write_survives_dependent_run_failure(
    host: Host,
    notebook: Notebook,
    runtime: protocol.RuntimeId,
    backend: ScriptedBackend,
) -> None:
    model = slider()
    model.state["label"] = "x"
    notebook.observe(be.ModelPublished(runtime, model))
    live: list[RoutedEvent] = []
    host.subscribe(
        live.append, notebook_id=notebook.id, kinds={"model", "run"}
    )
    response = asyncio.create_task(
        notebook.write_model(
            model.id,
            protocol.ModelWriteRequest(state={"value": 4.1, "label": "x"}),
            request_id="edit",
            request=None,
        )
    )
    write = await asyncio.wait_for(backend.writes.get(), 2)
    assert live == []
    confirmed: dict[str, protocol.JsonValue] = {"value": 4, "label": "x"}
    notebook.observe(be.ModelWriteResult(runtime, write.id, Ok(confirmed)))
    run = protocol.RunId("dependent")
    notebook.observe(
        be.Scheduled(
            run, protocol.RunRuntimeOrigin(), request_id=write.request_id
        )
    )
    assert await asyncio.wait_for(response, 2) == protocol.ModelWriteResponse(
        state=confirmed, patched=True, version=2
    )
    assert names(live) == ["model.patched", "run"]
    assert request_ids(live) == ["edit", "edit"]
    patch = live[0].event
    assert isinstance(patch, protocol.ModelPatchedEvent)
    assert patch.record.state == {"value": 4}
    assert live[0].run_id is None

    notebook.observe(be.Done(run, "failed", message="dependent cell failed"))
    assert request_ids(live) == ["edit", "edit", "edit"]
    assert current_model(host, notebook).state == confirmed


async def test_mutating_write_response_leaves_snapshot_and_replay_unchanged(
    host: Host,
    notebook: Notebook,
    runtime: protocol.RuntimeId,
    backend: ScriptedBackend,
) -> None:
    model = slider()
    notebook.observe(be.ModelPublished(runtime, model))
    _, ready = host.events(notebook_id=notebook.id, kinds={"model"})
    cursor = ready.event.id
    assert isinstance(cursor, str)
    live = subscribe_models(host, notebook)

    response = asyncio.create_task(
        notebook.write_model(
            model.id,
            protocol.ModelWriteRequest(state={"style": {"colors": ["blue"]}}),
            request_id="edit",
            request=None,
        )
    )
    write = await asyncio.wait_for(backend.writes.get(), 2)
    notebook.observe(be.ModelWriteResult(runtime, write.id, Ok(write.state)))
    reply = await asyncio.wait_for(response, 2)
    style = reply.state["style"]
    assert isinstance(style, dict)
    colors = style["colors"]
    assert isinstance(colors, list)
    colors.append("green")

    assert current_model(host, notebook).state["style"] == {"colors": ["blue"]}
    assert names(live) == ["model.patched"]
    patch, _ = host.events(cursor, notebook_id=notebook.id, kinds={"model"})
    assert isinstance(patch.event, protocol.ModelPatchedEvent)
    assert patch.event.record.state == {"style": {"colors": ["blue"]}}
    assert live == [patch]


async def test_concurrent_writes_follow_runtime_order(
    host: Host,
    notebook: Notebook,
    runtime: protocol.RuntimeId,
    backend: ScriptedBackend,
) -> None:
    model = slider()
    notebook.observe(be.ModelPublished(runtime, model))
    live = subscribe_models(host, notebook)

    async def write(value: int) -> protocol.ModelWriteResponse:
        return await notebook.write_model(
            model.id,
            protocol.ModelWriteRequest(state={"value": value}),
            request_id=str(value),
            request=None,
        )

    first = asyncio.create_task(write(4))
    second = asyncio.create_task(write(5))
    a = await asyncio.wait_for(backend.writes.get(), 2)
    b = await asyncio.wait_for(backend.writes.get(), 2)
    for command in (b, a):
        confirmed = command.state.copy()
        notebook.observe(
            be.ModelWriteResult(runtime, command.id, Ok(confirmed))
        )
        confirmed["value"] = -1

    first_reply = await asyncio.wait_for(first, 2)
    second_reply = await asyncio.wait_for(second, 2)
    assert first_reply.state == {"value": 4}
    assert second_reply.state == {"value": 5}
    assert (first_reply.version, second_reply.version) == (3, 2)
    assert request_ids(live) == ["5", "4"]
    assert current_model(host, notebook).state == {"value": 4}


@pytest.mark.parametrize("model_id", ["", ".", "..", "group/counter"])
def test_unaddressable_model_is_not_published(
    host: Host, notebook: Notebook, runtime: protocol.RuntimeId, model_id: str
) -> None:
    live = subscribe_models(host, notebook)
    model = replace(slider(), id=protocol.ModelId(model_id))
    notebook.observe(be.ModelPublished(runtime, model))
    assert live == []
    snapshot = host.events(notebook_id=notebook.id, kinds={"model"})
    assert names(snapshot) == ["ready"]


async def test_bad_model_replies_settle_both_requests(
    notebook: Notebook,
    runtime: protocol.RuntimeId,
    backend: ScriptedBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = slider()
    notebook.observe(be.ModelPublished(runtime, model))
    write = asyncio.create_task(
        notebook.write_model(
            model.id,
            protocol.ModelWriteRequest(state={"value": 4}),
            request_id="edit",
            request=None,
        )
    )
    call = asyncio.create_task(
        notebook.call_model(
            model.id, "read", {}, request_id="read", request=None
        )
    )
    edit = await asyncio.wait_for(backend.writes.get(), 2)
    read = await asyncio.wait_for(backend.model_calls.get(), 2)

    def fail_copy(_: object) -> None:
        raise RecursionError

    monkeypatch.setattr("marimo._core.notebook.deepcopy", fail_copy)
    notebook.observe(be.ModelWriteResult(runtime, edit.id, Ok(edit.state)))
    notebook.observe(be.ModelCallResult(runtime, read.id, Ok(4)))
    for reply in (write, call):
        with pytest.raises(HostError):
            await asyncio.wait_for(reply, 2)


@pytest.mark.parametrize(
    "withdraw", [True, False], ids=["removal", "runtime-exit"]
)
async def test_model_disappears_with_pending_requests(
    withdraw: bool,
    host: Host,
    notebook: Notebook,
    runtime: protocol.RuntimeId,
    backend: ScriptedBackend,
) -> None:
    model = slider()
    body = protocol.ModelWriteRequest(state={"value": 4})
    with pytest.raises(NotFound):
        await notebook.write_model(
            model.id, body, request_id="missing", request=None
        )
    notebook.observe(be.ModelPublished(runtime, model))
    response = asyncio.create_task(
        notebook.write_model(model.id, body, request_id="edit", request=None)
    )
    write = await asyncio.wait_for(backend.writes.get(), 2)
    result = asyncio.create_task(
        notebook.call_model(
            model.id, "read", {}, request_id="read", request=None
        )
    )
    call = await asyncio.wait_for(backend.model_calls.get(), 2)
    notebook.observe(
        be.ModelRemoved(runtime, model.id) if withdraw else be.Exited(runtime)
    )
    with pytest.raises(Conflict):
        await asyncio.wait_for(response, 2)
    with pytest.raises(Conflict):
        await asyncio.wait_for(result, 2)
    if withdraw:
        notebook.observe(be.ModelPublished(runtime, model))
        notebook.observe(
            be.ModelWriteResult(runtime, write.id, Ok({"value": 4}))
        )
        notebook.observe(be.ModelCallResult(runtime, call.id, Ok(4)))
        assert current_model(host, notebook) == model
