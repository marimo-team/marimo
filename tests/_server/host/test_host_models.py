# Copyright 2026 Marimo. All rights reserved.
"""Widget model lifetime, writes, and messages through the notebook API."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import pytest

from marimo._core import backend as be, protocol
from marimo._core.errors import Conflict
from marimo._runtime.commands import (
    InvokeModelFunctionCommand,
    SendModelCommand,
    UpdateModelCommand,
)
from marimo._server.host.backend import SessionBackend
from tests._server.host.drive import finished, wait_for
from tests._server.host.live import (
    cell_ids,
    console_text,
    key,
    model_stream,
    open_host,
    run_cells,
    write_outcome,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from starlette.applications import Starlette

    from tests._server.host.drive import Response


async def test_slider_model(tmp_path: Path) -> None:
    source = """import marimo
app = marimo.App()

@app.cell
def _():
    import marimo as mo
    s = mo.ui.slider(0, 10, value=3)
    s
    return (s,)

@app.cell
def _(s):
    print(f"slider value {s.value}")
    return
"""
    async with open_host(tmp_path, source) as (app, notebook_id, first):
        base = f"/notebooks/{notebook_id}"
        cells = cell_ids(first)

        await run_cells(app, base, first, cells, "create")
        async with model_stream(app, base) as second:
            [model] = second.objects("model")
            assert model["contract"] == "marimo.ui.slider.v1"
            assert model["state"] == {"value": 3}
            assert model["config"]["stop"] == 10
            path = f"{base}/models/{model['id']}/update"
            rejected = await finished(
                app, "POST", path, headers=key("good"), body=b'{"state":[]}'
            )
            assert rejected.status == 400
            for request_id, value, outcome in [
                ("good", 4, "applied"),
                ("bad", "abc", "failed"),
                ("numeric-string", "4", "failed"),
                ("boolean", True, "failed"),
            ]:
                response = await finished(
                    app,
                    "POST",
                    path,
                    headers=key(request_id),
                    body=json.dumps({"state": {"value": value}}).encode(),
                )
                assert response.status == 202, response.body
                assert response.json() == {
                    "id": model["id"],
                    "request_id": request_id,
                }
                if request_id == "good":
                    retry = await finished(
                        app,
                        "POST",
                        path,
                        headers=key("good"),
                        body=b'{"state":{"value":4}}',
                    )
                    assert retry.status == 202
                    assert retry.json() == response.json()
                    conflict = await finished(
                        app,
                        "POST",
                        path,
                        headers=key("good"),
                        body=b'{"state":{"value":5}}',
                    )
                    assert conflict.status == 409
                for stream in (first, second):
                    assert await write_outcome(stream, request_id) == {
                        "id": model["id"],
                        "outcome": outcome,
                        "state": {"value": 4},
                    }
                    batch = [
                        r
                        for r in stream.records
                        if r.get("data", {}).get("request_id") == request_id
                        and r.get("event", "").startswith("model")
                    ]
                    requested = batch.pop(0)
                    assert requested["event"] == "model.update.requested"
                    assert requested["data"]["request"] == {
                        "id": model["id"],
                        "state": {"value": value},
                    }
                    if outcome == "applied":
                        assert [r["event"] for r in batch] == [
                            "model",
                            "model.update",
                        ]
                        assert batch[0]["data"]["model"] == {
                            **model,
                            "state": {"value": 4},
                        }
                    else:
                        assert [r["event"] for r in batch] == ["model.update"]

            async with model_stream(app, base) as snapshot:
                assert snapshot.names() == ["model", "ready"]
                assert snapshot.records[0]["data"]["model"]["state"] == {
                    "value": 4
                }
            await run_cells(app, base, first, cells, "rerun")
            # The rerun is a barrier after the writes. Only the successful
            # write scheduled a dependent execution between the two cell runs.
            prints = [
                text for text in console_text(first) if "slider value" in text
            ]
            assert prints == [
                "slider value 3",
                "slider value 4",
                "slider value 3",
            ]
            assert "model.removed" in second.names()
            new_id = first.objects("model")[-1]["id"]
            assert new_id != model["id"]
            unchanged = await finished(
                app,
                "POST",
                f"{base}/models/{new_id}/update",
                headers=key("unchanged"),
                body=b'{"state":{"value":3}}',
            )
            assert unchanged.status == 202
            for stream in (first, second):
                update = await write_outcome(stream, "unchanged")
                assert update["outcome"] == "applied"
                assert [
                    r["event"]
                    for r in stream.records
                    if r.get("event", "").startswith("model")
                    and r["data"].get("request_id") == "unchanged"
                ] == ["model.update.requested", "model.update"]
            stale = await finished(
                app,
                "POST",
                path,
                headers=key("stale"),
                body=b'{"state":{"value":8}}',
            )
            assert stale.status == 404
            stop = await finished(
                app, "DELETE", f"{base}/runtime", headers=key("stop")
            )
            assert stop.status == 202
            await wait_for(
                first,
                lambda s: any(
                    r.get("event") == "model.removed"
                    and r["data"]["id"] == new_id
                    for r in s.records
                ),
            )
            restart = await finished(
                app, "PUT", f"{base}/runtime", headers=key("start-again")
            )
            assert restart.status == 202
            await wait_for(first, lambda s: "runtime.removed" in s.names())
            assert not any(
                r.get("data", {}).get("request_id") == "stale"
                for r in first.records
            )
            assert first.names().index("runtime.removed") > max(
                i
                for i, name in enumerate(first.names())
                if name == "model.removed"
            )


async def test_restored_slider_publishes_its_own_model(tmp_path: Path) -> None:
    source = """import marimo
app = marimo.App()

@app.cell
def _():
    import marimo as mo
    from marimo._save.stubs.ui_element_stub import UIElementStub
    slider = mo.ui.slider(0, 10, value=3)
    restored = UIElementStub(slider).load()
    return restored, slider
"""
    async with open_host(tmp_path, source) as (app, notebook_id, events):
        base = f"/notebooks/{notebook_id}"
        await run_cells(app, base, events, cell_ids(events), "restore")
        async with model_stream(app, base) as snapshot:
            models = snapshot.objects("model")
            assert len({model["id"] for model in models}) == 2
            assert all(
                model["contract"] == "marimo.ui.slider.v1"
                and model["state"] == {"value": 3}
                for model in models
            )


@pytest.mark.parametrize(
    "display",
    ["mo.hstack([s])", "mo.output.append(s)", "mo.output.replace(s)"],
)
async def test_slider_lifetime_follows_last_reporting_execution(
    tmp_path: Path,
    display: str,
) -> None:
    source = """import marimo
app = marimo.App()

@app.cell
def _():
    import marimo as mo
    s = mo.ui.slider(0, 10)
    return mo, s

@app.cell
def _(mo, s):
    DISPLAY
    return
"""
    async with open_host(tmp_path, source.replace("DISPLAY", display)) as (
        app,
        notebook_id,
        events,
    ):
        base = f"/notebooks/{notebook_id}"
        cells = cell_ids(events)
        await run_cells(app, base, events, cells, "create")
        await run_cells(app, base, events, [cells[1]], "redisplay")
        reports = events.objects("model")
        assert len(reports) == 3
        assert len({r["id"] for r in reports}) == 1
        assert "model.removed" not in events.names()
        result = await finished(
            app,
            "POST",
            f"{base}/edits",
            headers=key("delete"),
            body=json.dumps(
                {
                    "changes": [
                        {
                            "kind": "delete_cell",
                            "id": cells[1],
                            "base_etag": "*",
                        }
                    ]
                }
            ).encode(),
        )
        assert result.status == 200, result.body
        async with model_stream(app, base) as snapshot:
            assert "model" not in snapshot.names()
        assert [
            r["data"]["id"]
            for r in events.records
            if r.get("event") == "model.removed"
        ] == [reports[0]["id"]]


async def test_writes_to_anonymous_and_collected_sliders(
    tmp_path: Path,
) -> None:
    source = """import marimo
app = marimo.App()

@app.cell
def _():
    import marimo as mo
    _discard = mo.ui.slider(0, 10, value=7, label="collected")
    del _discard
    mo.output.append(mo.ui.slider(0, 10, label="replaced"))
    mo.hstack([mo.ui.slider(steps=[1, 3, 9], label="shown")])
    return
"""
    async with open_host(tmp_path, source) as (app, notebook_id, events):
        base = f"/notebooks/{notebook_id}"
        cells = cell_ids(events)
        await run_cells(app, base, events, cells, "create")
        async with model_stream(app, base) as observer:
            models = {
                model["config"]["label"]: model
                for model in observer.objects("model")
            }
            for label, request_id, index in [
                ("collected", "gone", 2),
                ("shown", "first", 1),
                ("shown", "first", 1),
                ("shown", "second", 2),
            ]:
                response = await finished(
                    app,
                    "POST",
                    f"{base}/models/{models[label]['id']}/update",
                    headers=key(request_id),
                    body=json.dumps({"state": {"value": index}}).encode(),
                )
                assert response.status == 202, response.body
            await write_outcome(observer, "second")
            updates = [
                r["data"]
                for r in observer.records
                if r.get("event") == "model.update"
            ]
            assert [
                (u["request_id"], u["update"]["outcome"], u["update"]["state"])
                for u in updates
            ] == [
                ("gone", "failed", {"value": 7}),
                ("first", "applied", {"value": 1}),
                ("second", "applied", {"value": 2}),
            ]


@asynccontextmanager
async def table_host(
    tmp_path: Path, mode: str, *, initial: list[int] | None = None
) -> AsyncIterator[tuple[Starlette, str, Response, list[str]]]:
    pytest.importorskip("pandas")
    source = """import marimo
app = marimo.App()

@app.cell
def _():
    import marimo as mo
    import pandas as pd
    table = mo.ui.table(
        pd.DataFrame({"fruit": ["banana", "apple"]}),
        selection=MODE,
        initial_selection=INITIAL,
        style_cell=lambda _row, _column, _value: {"color": "green"},
    )
    table
    return (table,)

@app.cell
def _(table):
    print("selection", table.value["fruit"].tolist())
    return
"""
    async with open_host(
        tmp_path,
        source.replace("MODE", repr(mode)).replace(
            "INITIAL", repr([0] if initial is None else initial)
        ),
    ) as (
        app,
        notebook_id,
        first,
    ):
        base = f"/notebooks/{notebook_id}"
        cells = cell_ids(first)
        await run_cells(app, base, first, cells, "create-table")
        yield app, base, first, cells


@pytest.mark.parametrize("mode", ["single", "multi"])
async def test_table_row_selection(tmp_path: Path, mode: str) -> None:
    async with table_host(tmp_path, mode) as (app, base, first, _):
        async with model_stream(app, base) as observer:
            [model] = observer.objects("model")
            assert model["contract"] == "marimo.ui.table.v1"
            assert model["config"]["has-stable-row-id"]
            assert model["state"] == {"value": [0]}
            confirmed: list[int | str] = [0]
            cases: list[tuple[str, list[int | str], str]] = [
                ("select-apple", ["1"], "applied"),
                (
                    "two-rows",
                    [0, 1],
                    "applied" if mode == "multi" else "failed",
                ),
                ("duplicate", ["1", 1], "failed"),
                ("missing", [99], "failed"),
                ("malformed", [True], "failed"),
                ("clear", [], "applied"),
            ]
            for request_id, value, outcome in cases:
                response = await finished(
                    app,
                    "POST",
                    f"{base}/models/{model['id']}/update",
                    headers=key(request_id),
                    body=json.dumps({"state": {"value": value}}).encode(),
                )
                assert response.status == 202
                if outcome == "applied":
                    confirmed = value
                assert await write_outcome(observer, request_id) == {
                    "id": model["id"],
                    "outcome": outcome,
                    "state": {"value": confirmed},
                }
                [request] = [
                    r["data"]["request"]
                    for r in observer.records
                    if r.get("event") == "model.update.requested"
                    and r["data"]["request_id"] == request_id
                ]
                assert request == {
                    "id": model["id"],
                    "state": {"value": value},
                }
            async with model_stream(app, base) as late:
                assert late.records[0]["data"]["model"]["state"] == {
                    "value": confirmed
                }
            await wait_for(
                first,
                lambda stream: "selection ['apple']" in console_text(stream),
            )


async def test_table_preserves_initial_row_ids(tmp_path: Path) -> None:
    initial = [0, 0, 99]
    async with table_host(tmp_path, "multi", initial=initial) as (
        app,
        base,
        first,
        _,
    ):
        async with model_stream(app, base) as observer:
            [model] = observer.objects("model")
            assert model["state"] == {"value": initial}
            await wait_for(
                first,
                lambda s: "selection ['banana']" in console_text(s),
            )


@pytest.mark.parametrize(
    "mode", ["single", "multi", "single-cell", "multi-cell", None]
)
async def test_positional_table_model(
    tmp_path: Path, mode: str | None
) -> None:
    source = f"""import marimo
app = marimo.App()

@app.cell
def _():
    import marimo as mo
    t = mo.ui.table(["pear", "apple"], selection={mode!r})
    return (t,)

@app.cell
def _(t):
    print("picked", t.value)
    return
"""
    async with open_host(tmp_path, source) as (app, notebook_id, stream):
        base = f"/notebooks/{notebook_id}"
        await run_cells(app, base, stream, cell_ids(stream), "create")
        async with model_stream(app, base) as observer:
            [model] = observer.objects("model")
            assert model["config"]["selection"] == mode
            assert model["config"]["has-stable-row-id"] is False
            path = f"{base}/models/{model['id']}"
            search = await finished(
                app,
                "POST",
                f"{path}/send",
                headers=key("search"),
                body=json.dumps(
                    {
                        "message": {
                            "contract": "marimo.rpc.v1",
                            "type": "call",
                            "function": "search",
                            "args": {
                                "page_size": 1,
                                "page_number": 0,
                                "query": "apple",
                            },
                        }
                    }
                ).encode(),
            )
            assert search.status == 202
            await wait_for(observer, lambda s: "model.message" in s.names())
            reply = next(
                r["data"]["message"]["payload"]
                for r in observer.records
                if r.get("event") == "model.message"
            )
            assert json.loads(reply["value"]["data"]) == [{"value": "apple"}]
            if mode is None:
                return
            value: list[str | dict[str, str]] = (
                [{"rowId": "0", "columnName": "value"}]
                if mode.endswith("-cell")
                else ["0"]
            )
            update = await finished(
                app,
                "POST",
                f"{path}/update",
                headers=key("pick"),
                body=json.dumps({"state": {"value": value}}).encode(),
            )
            assert update.status == 202
            outcome = await write_outcome(observer, "pick")
            assert outcome["outcome"] == "applied"
            assert outcome["state"] == {"value": value}
            [requested] = [
                r["data"]["request"]
                for r in observer.records
                if r.get("event") == "model.update.requested"
                and r["data"]["request_id"] == "pick"
            ]
            assert requested == {"id": model["id"], "state": {"value": value}}
            await wait_for(
                stream,
                lambda s: any("apple" in text for text in console_text(s)),
            )


async def test_table_model_rpc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dispatched: list[str] = []
    submit = SessionBackend._submit_model

    def record_call(
        backend: SessionBackend,
        command: InvokeModelFunctionCommand
        | UpdateModelCommand
        | SendModelCommand,
    ) -> None:
        if isinstance(command, InvokeModelFunctionCommand):
            dispatched.append(command.function_name)
        submit(backend, command)

    monkeypatch.setattr(SessionBackend, "_submit_model", record_call)
    async with table_host(tmp_path, "single") as (app, base, first, cells):
        async with model_stream(app, base) as observer:
            [model] = observer.objects("model")
            assert model["contract"] == "marimo.ui.table.v1"
            assert model["state"] == {"value": [0]}
            first_live = len(first.records)
            cursor = observer.records[-1]["id"]
            path = f"{base}/models/{model['id']}/send"
            call = {
                "contract": "marimo.rpc.v1",
                "type": "call",
                "function": "get_size_bytes",
                "args": {},
            }

            malformed = await finished(
                app,
                "POST",
                path,
                headers=key("malformed"),
                body=json.dumps({"message": {**call, "args": []}}).encode(),
            )
            assert malformed.status == 400, malformed.body
            page = {"page_size": 1, "page_number": 0}
            searches = [
                (
                    fruit,
                    {
                        **call,
                        "function": "search",
                        "args": {**page, "query": fruit},
                    },
                )
                for fruit in ("apple", "banana")
            ]
            condition = {
                "type": "condition",
                "column_id": "fruit",
                "operator": "contains",
                "value": "app",
                "negate": False,
            }
            filters = {
                "type": "group",
                "operator": "and",
                "children": [condition],
            }
            filtered = {
                **call,
                "function": "search",
                "args": {**page, "filters": filters},
            }
            calls = [
                ("size", call),
                ("column-filter", filtered),
                (
                    "top-k",
                    {
                        **call,
                        "function": "calculate_top_k_rows",
                        "args": {"column": "fruit", "k": 1},
                    },
                ),
                *[
                    (
                        name,
                        {
                            **call,
                            "function": "search",
                            "args": {
                                **page,
                                "sort": [{"by": "fruit", "descending": desc}],
                            },
                        },
                    )
                    for name, desc in (
                        ("ascending", False),
                        ("descending", True),
                    )
                ],
                ("summaries", {**call, "function": "get_column_summaries"}),
                ("metadata", {**call, "function": "get_export_metadata"}),
                *searches,
                ("missing", {**call, "function": "_get_export_metadata"}),
                (
                    "invalid-args",
                    {
                        **call,
                        "args": {
                            "unexpected": {"nested": [1, None, "sample"]}
                        },
                    },
                ),
            ]
            for request_id, message in [*calls, searches[0]]:
                accepted = await finished(
                    app,
                    "POST",
                    path,
                    headers=key(request_id),
                    body=json.dumps({"message": message}).encode(),
                )
                assert accepted.status == 202, accepted.body
                assert accepted.json() == {
                    "id": model["id"],
                    "request_id": request_id,
                }

            # The kernel queues this run after the calls.
            await run_cells(app, base, first, [cells[1]], "barrier")
            live = first.records[first_live:]
            [run] = [
                r["data"]
                for r in live
                if r.get("event") == "run"
                and r["data"]["run"]["state"]["status"] == "completed"
            ]
            assert run["request_id"] == "barrier"
            model_events = [
                r for r in live if r.get("event", "").startswith("model")
            ]
            request_ids = {request_id for request_id, _ in calls}
            await wait_for(
                observer,
                lambda s: s.names().count("model.message") >= len(request_ids),
            )
            assert observer.records[2:] == model_events
            assert len(model_events) == len(calls) * 2
            for request_id, message in calls:
                requested, reply = [
                    r
                    for r in model_events
                    if r["data"]["request_id"] == request_id
                ]
                assert requested["event"] == "model.send.requested"
                assert requested["data"]["request"]["id"] == model["id"]
                assert requested["data"]["request"]["message"] == message
                assert reply["event"] == "model.message"

            async with model_stream(app, base, cursor=cursor) as replay:
                assert replay.records[:-1] == model_events
            assert dispatched == [message["function"] for _, message in calls]

            payloads = {}
            for event in model_events:
                if event["event"] != "model.message":
                    continue
                data = event["data"]
                assert data["time"]
                assert data["message"]["id"] == model["id"]
                payloads[data["request_id"]] = data["message"]["payload"]
            assert payloads.keys() == request_ids
            result = payloads["size"]
            size = result["value"]["size_bytes"]
            assert type(size) is int
            assert size > 0
            assert result == {
                "contract": "marimo.rpc.v1",
                "type": "result",
                "value": {"size_bytes": size},
            }
            for name, fruit in (
                ("ascending", "apple"),
                ("descending", "banana"),
            ):
                [row] = json.loads(payloads[name]["value"]["data"])
                assert row["fruit"] == fruit
            assert payloads["column-filter"]["value"]["total_rows"] == 1
            assert payloads["metadata"] == {
                "contract": "marimo.rpc.v1",
                "type": "result",
                "value": {
                    "geometry_columns": [],
                    "primary_geometry_column": None,
                    "default_geometry_column": None,
                    "formats": {},
                },
            }
            for fruit, _ in searches:
                search = payloads[fruit]
                assert search["contract"] == "marimo.rpc.v1"
                assert search["type"] == "result"
                assert search["value"]["total_rows"] == 1
                [row] = json.loads(search["value"]["data"])
                assert row["fruit"] == fruit
            assert payloads["apple"]["value"]["cell_styles"] == {
                "1": {"fruit": {"color": "green"}}
            }
            for request_id, code in [
                ("missing", "not-found"),
                ("invalid-args", "invalid-args"),
            ]:
                payload = payloads[request_id]
                assert payload["contract"] == "marimo.rpc.v1"
                assert payload["type"] == "error"
                assert payload["code"] == code

            assert console_text(first).count("selection ['banana']") == 2
            async with model_stream(app, base) as late:
                assert late.names() == ["model", "ready"]
                assert late.records[0]["data"]["model"] == model
            async with model_stream(app, base, cursor="expired") as reset:
                assert reset.names() == ["reset", "model", "ready"]
                assert reset.records[1]["data"] == {"model": model}

            await run_cells(app, base, first, cells, "replace-table")
            stale = await finished(
                app,
                "POST",
                path,
                headers=key("stale"),
                body=json.dumps({"message": call}).encode(),
            )
            assert stale.status == 404, stale.body


async def test_immediate_model_reply_and_failed_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = 0
    async with table_host(tmp_path, "single") as (app, base, _, _):
        host = app.state.host_context.bridge.host
        notebook = await host.notebook(next(iter(host.notebooks)))
        backend = notebook.backend
        assert isinstance(backend, SessionBackend)
        calls = backend._model_calls

        def submit(command: InvokeModelFunctionCommand) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise Conflict("Dispatch failed")
            calls.finish(
                command.function_call_id,
                protocol.ModelPayload(
                    id=protocol.ModelId(command.namespace),
                    payload={
                        "contract": "marimo.rpc.v1",
                        "type": "result",
                        "value": 0,
                    },
                ),
            )
            raise RuntimeError("Transport closed after reply")

        monkeypatch.setattr(calls, "_submit", submit)
        async with model_stream(app, base) as observer:
            model = observer.records[0]["data"]["model"]
            cursor = observer.records[-1]["id"]
            body = b'{"message":{"contract":"marimo.rpc.v1","type":"call","function":"get_size_bytes","args":{}}}'
            for status in (409, 202, 202):
                response = await finished(
                    app,
                    "POST",
                    f"{base}/models/{model['id']}/send",
                    headers=key("retry"),
                    body=body,
                )
                assert response.status == status
                if status == 409:
                    async with model_stream(
                        app, base, cursor=cursor
                    ) as replay:
                        assert replay.names() == ["ready"]

            async with model_stream(app, base, cursor=cursor) as replay:
                assert replay.names() == [
                    "model.send.requested",
                    "model.message",
                    "ready",
                ]
                assert observer.records[2:] == replay.records[:-1]
            assert attempts == 2


@pytest.mark.parametrize("dispose", [False, True])
async def test_pending_rpc_settles_on_teardown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dispose: bool
) -> None:
    async with table_host(tmp_path, "single") as (app, base, _, _):
        host = app.state.host_context.bridge.host
        notebook = await host.notebook(next(iter(host.notebooks)))
        backend = notebook.backend
        assert isinstance(backend, SessionBackend)
        runtime_id = notebook.runtime.id
        monkeypatch.setattr(backend._model_calls, "_submit", lambda _: None)
        async with model_stream(app, base) as observer:
            model = observer.records[0]["data"]["model"]
            path = f"{base}/models/{model['id']}/send"
            body = b'{"message":{"contract":"marimo.rpc.v1","type":"call","function":"search","args":{}}}'
            response = await finished(
                app, "POST", path, headers=key("pending"), body=body
            )
            assert response.status == 202
            if dispose:
                host.remove_notebook(notebook.id)
            else:

                def exit_before_dispatch(
                    _: InvokeModelFunctionCommand,
                ) -> None:
                    notebook.observe(be.Exited(runtime_id, "Kernel exited"))
                    raise Conflict("Kernel queue closed")

                monkeypatch.setattr(
                    backend._model_calls, "_submit", exit_before_dispatch
                )
                rejected = await finished(
                    app, "POST", path, headers=key("rejected"), body=body
                )
                assert rejected.status == 409

            await wait_for(observer, lambda s: "model.removed" in s.names())
            assert observer.names()[2:] == [
                "model.send.requested",
                "model.message",
                "model.removed",
            ]
            reply = observer.records[3]["data"]
            assert reply["request_id"] == "pending"
            assert reply["message"]["payload"]["code"] == "removed"


async def test_model_request_payloads_live_and_replay(tmp_path: Path) -> None:
    source = """import marimo
app = marimo.App()

@app.cell
def _():
    import marimo as mo
    class _Unknown(mo.ui.slider):
        _model_contract = "vendor.unknown.v1"
    password = mo.ui.text(kind="password")
    password
    unknown = _Unknown(0, 10)
    table = mo.ui.table(["one", "two"], show_search=False)
    return password, table, unknown

@app.cell
def _(password):
    print("Password length", len(password.value))
    return
"""
    async with open_host(tmp_path, source) as (app, notebook_id, first):
        base = f"/notebooks/{notebook_id}"
        await run_cells(app, base, first, cell_ids(first), "create")
        async with model_stream(app, base) as observer:
            cursor = observer.records[-1]["id"]
            ids = {
                model["contract"]: model["id"]
                for model in observer.objects("model")
            }
            table = ids["marimo.ui.table.v1"]
            requests: list[tuple[str, str, dict[str, object]]] = [
                (
                    ids["marimo.ui.text.v1"],
                    "password",
                    {"state": {"value": "sensitive"}},
                ),
                (
                    ids["vendor.unknown.v1"],
                    "unknown",
                    {"state": {"value": "sensitive"}},
                ),
                (
                    table,
                    "search",
                    {
                        "message": {
                            "contract": "marimo.rpc.v1",
                            "type": "call",
                            "function": "search",
                            "args": {
                                "query": "typed query",
                                "page_number": 0,
                                "page_size": 10,
                            },
                        }
                    },
                ),
                (
                    table,
                    "custom",
                    {
                        "message": {
                            "contract": "marimo.custom.v1",
                            "content": "sensitive",
                        },
                        "buffers": ["c2Vuc2l0aXZl"],
                    },
                ),
            ]
            for model_id, request_id, body in requests:
                operation = "update" if "state" in body else "send"
                response = await finished(
                    app,
                    "POST",
                    f"{base}/models/{model_id}/{operation}",
                    headers=key(request_id),
                    body=json.dumps(body).encode(),
                )
                assert response.status == 202

            await wait_for(
                observer,
                lambda s: any(
                    r.get("event") == "model.message"
                    and r["data"].get("request_id") == "search"
                    for r in s.records
                ),
            )
            async with model_stream(app, base, cursor=cursor) as replay:
                for stream in (observer, replay):
                    requested = [
                        r["data"]
                        for r in stream.records
                        if r.get("event", "").endswith(".requested")
                    ]
                    assert [r["request_id"] for r in requested] == [
                        "password",
                        "unknown",
                        "search",
                        "custom",
                    ]
                    assert [event["request"] for event in requested] == [
                        {"id": model_id, **body}
                        for model_id, _, body in requests
                    ]
                    [outcome] = [
                        frame["data"]["update"]
                        for frame in stream.records
                        if frame.get("event") == "model.update"
                        and frame["data"]["request_id"] == "password"
                    ]
                    assert outcome == {
                        "id": ids["marimo.ui.text.v1"],
                        "outcome": "applied",
                        "state": {"value": "sensitive"},
                    }

            await run_cells(
                app, base, first, [cell_ids(first)[1]], "check-password"
            )
            assert b"Password length 9" in first.body
            async with model_stream(app, base) as late:
                [password_record] = [
                    model
                    for model in late.objects("model")
                    if model["id"] == ids["marimo.ui.text.v1"]
                ]
                assert password_record["state"] == {"value": "sensitive"}


async def test_chat_chunks_are_kernel_messages(tmp_path: Path) -> None:
    source = """import marimo
app = marimo.App()

@app.cell
def _():
    import marimo as mo
    chat = mo.ui.chat(lambda messages: "hello")
    chat
    return (chat,)

@app.cell
def _(chat):
    print("history", [item.content for item in chat.value])
    return
"""
    async with open_host(tmp_path, source) as (app, notebook_id, stream):
        base = f"/notebooks/{notebook_id}"
        cells = cell_ids(stream)
        await run_cells(app, base, stream, cells, "create")
        [model] = stream.objects("model")
        assert model["contract"] == "marimo.ui.chat.v1"
        path = f"{base}/models/{model['id']}/send"
        malformed = [
            {"message": {"contract": "marimo.custom.v1"}},
            {
                "message": {"contract": "marimo.custom.v1", "content": None},
                "buffers": ["?"],
            },
        ]
        for i, body in enumerate(malformed):
            response = await finished(
                app,
                "POST",
                path,
                headers=key(f"malformed-{i}"),
                body=json.dumps(body).encode(),
            )
            assert response.status == 400, response.body
        prompt = {
            "contract": "marimo.rpc.v1",
            "type": "call",
            "function": "send_prompt",
            "args": {
                "messages": [{"role": "user", "content": "hi"}],
                "config": model["config"]["config"],
                "request_id": "prompt",
            },
        }
        response = await finished(
            app,
            "POST",
            path,
            headers=key("prompt"),
            body=json.dumps({"message": prompt}).encode(),
        )
        assert response.status == 202, response.body
        await wait_for(
            stream,
            lambda s: any(
                r.get("event") == "model.message"
                and r["data"].get("request_id") == "prompt"
                for r in s.records
            ),
        )
        [requested] = [
            r["data"]["request"]["message"]
            for r in stream.records
            if r.get("event") == "model.send.requested"
            and r["data"]["request_id"] == "prompt"
        ]
        assert requested == prompt
        messages = [
            r["data"]["message"]["payload"]
            for r in stream.records
            if r.get("event") == "model.message"
        ]
        assert messages.pop() == {
            "contract": "marimo.rpc.v1",
            "type": "result",
            "value": None,
        }
        assert all(m["contract"] == "marimo.custom.v1" for m in messages)
        chunks = [m["content"] for m in messages]
        assert all(c["message_id"] == "prompt" for c in chunks)
        assert [
            c["content"]["delta"]
            for c in chunks
            if c["content"] and c["content"].get("type") == "text-delta"
        ] == ["hello"]
        assert [c["is_final"] for c in chunks].count(True) == 1
        assert chunks[-1]["is_final"]
        await wait_for(
            stream,
            lambda s: any(
                r.get("event") == "console"
                and r["data"]["console"]["content"].get("text", "").strip()
                == "history ['hi', 'hello']"
                for r in s.records
            ),
        )
        async with model_stream(app, base) as late:
            assert late.names() == ["model", "ready"]
            messages = late.records[0]["data"]["model"]["state"]["value"][
                "messages"
            ]
            assert [message["content"] for message in messages] == [
                "hi",
                "hello",
            ]

        for function, args, expected in [
            ("delete_chat_message", {"index": 0}, ["hello"]),
            ("delete_chat_history", {}, []),
        ]:
            start = len(stream.records)
            response = await finished(
                app,
                "POST",
                path,
                headers=key(function),
                body=json.dumps(
                    {
                        "message": {
                            **prompt,
                            "function": function,
                            "args": args,
                        },
                    }
                ).encode(),
            )
            assert response.status == 202, response.body
            await wait_for(
                stream,
                lambda s: "model" in s.names()[start:],  # noqa: B023
            )
            [updated] = [
                r["data"]["model"]
                for r in stream.records[start:]
                if r.get("event") == "model"
            ]
            messages = updated["state"]["value"]["messages"]
            assert [message["content"] for message in messages] == expected
