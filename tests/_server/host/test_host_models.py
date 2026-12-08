# Copyright 2026 Marimo. All rights reserved.
"""Widget model lifetime, writes, and messages through the notebook API."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

import pytest

from tests._server.host.drive import finished, wait_for
from tests._server.host.live import (
    cell_ids,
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
            [model] = [
                r["data"]["model"]
                for r in second.records
                if r.get("event") == "model"
            ]
            assert model["contract"] == "marimo.ui.slider.v1"
            assert model["state"] == {"value": 3}
            assert model["config"]["stop"] == 10
            path = f"{base}/models/{model['id']}/update"
            for request_id, value, outcome in [
                ("good", 4, "applied"),
                ("bad", "abc", "failed"),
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
                        and r.get("event") in ("model", "model.update")
                    ]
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
                assert snapshot.records[0]["data"]["model"]["state"] == {
                    "value": 4
                }
            await run_cells(app, base, first, cells, "rerun")
            # The rerun is a barrier after both writes. Only the successful
            # write scheduled a dependent execution between the two cell runs.
            prints = [
                r["data"]["console"]["content"]["text"].strip()
                for r in first.records
                if r.get("event") == "console"
                and r["data"]["console"]["content"].get("kind") == "text"
                and "slider value" in r["data"]["console"]["content"]["text"]
            ]
            assert prints == [
                "slider value 3",
                "slider value 4",
                "slider value 3",
            ]
            assert "model.removed" in second.names()
            new_id = [
                r["data"]["model"]["id"]
                for r in first.records
                if r.get("event") == "model"
            ][-1]
            assert new_id != model["id"]
            unchanged = await finished(
                app,
                "POST",
                f"{base}/models/{new_id}/update",
                headers=key("unchanged"),
                body=b'{"state":{"value":3}}',
            )
            assert unchanged.status == 202
            assert (await write_outcome(second, "unchanged"))[
                "outcome"
            ] == "applied"
            assert not any(
                r.get("event") == "model"
                and r["data"].get("request_id") == "unchanged"
                for r in second.records
            )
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
            assert first.names().index("runtime.removed") > max(
                i
                for i, name in enumerate(first.names())
                if name == "model.removed"
            )


async def test_slider_lifetime_follows_last_reporting_execution(
    tmp_path: Path,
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
    mo.hstack([s])
    return
"""
    async with open_host(tmp_path, source) as (app, notebook_id, events):
        base = f"/notebooks/{notebook_id}"
        cells = cell_ids(events)
        await run_cells(app, base, events, cells, "create")
        await run_cells(app, base, events, [cells[1]], "redisplay")
        reports = [
            r["data"]["model"]
            for r in events.records
            if r.get("event") == "model"
        ]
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
    mo.hstack([mo.ui.slider(steps=[1, 3, 9], label="shown")])
    return
"""
    async with open_host(tmp_path, source) as (app, notebook_id, events):
        base = f"/notebooks/{notebook_id}"
        cells = cell_ids(events)
        await run_cells(app, base, events, cells, "create")
        async with model_stream(app, base) as observer:
            models = {
                r["data"]["model"]["config"]["label"]: r["data"]["model"]
                for r in observer.records
                if r.get("event") == "model"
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
            [model] = [
                r["data"]["model"]
                for r in observer.records
                if r.get("event") == "model"
            ]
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
            async with model_stream(app, base) as late:
                assert late.records[0]["data"]["model"]["state"] == {
                    "value": confirmed
                }
            await wait_for(
                first,
                lambda stream: any(
                    r["data"]["console"]["content"].get("text", "").strip()
                    == "selection ['apple']"
                    for r in stream.records
                    if r.get("event") == "console"
                ),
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
            [model] = [
                r["data"]["model"]
                for r in observer.records
                if r.get("event") == "model"
            ]
            assert model["state"] == {"value": initial}
            await wait_for(
                first,
                lambda s: any(
                    r["data"]["console"]["content"].get("text", "").strip()
                    == "selection ['banana']"
                    for r in s.records
                    if r.get("event") == "console"
                ),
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
            [model] = [
                r["data"]["model"]
                for r in observer.records
                if r.get("event") == "model"
            ]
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
            value = (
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
            await wait_for(
                stream,
                lambda s: any(
                    "apple" in r["data"]["console"]["content"].get("text", "")
                    for r in s.records
                    if r.get("event") == "console"
                ),
            )


async def test_table_model_rpc(tmp_path: Path) -> None:
    async with table_host(tmp_path, "single") as (app, base, first, cells):
        async with model_stream(app, base) as observer:
            [model] = [
                r["data"]["model"]
                for r in observer.records
                if r.get("event") == "model"
            ]
            assert model["contract"] == "marimo.ui.table.v1"
            assert model["state"] == {"value": [0]}
            first_live = len(first.records)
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
            calls = [
                ("size", call),
                ("size", call),
                ("metadata", {**call, "function": "get_export_metadata"}),
                (
                    "search",
                    {
                        **call,
                        "function": "search",
                        "args": {
                            "page_size": 1,
                            "page_number": 0,
                            "query": "apple",
                        },
                    },
                ),
                ("missing", {**call, "function": "_get_export_metadata"}),
                ("invalid-args", {**call, "args": {"unexpected": True}}),
            ]
            for request_id, message in calls:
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
            expected_events = ["model.message"] * len(request_ids)
            assert [r["event"] for r in model_events] == expected_events
            await wait_for(
                observer,
                lambda s: s.names().count("model.message") >= len(request_ids),
            )
            assert observer.names() == ["model", "ready"] + expected_events
            assert [
                r
                for r in observer.records
                if r.get("event") == "model.message"
            ] == model_events

            payloads = {}
            for event in model_events:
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
            search = payloads["search"]
            assert search["contract"] == "marimo.rpc.v1"
            assert search["type"] == "result"
            assert search["value"]["total_rows"] == 1
            [row] = json.loads(search["value"]["data"])
            assert row["fruit"] == "apple"
            assert search["value"]["cell_styles"] == {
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

            assert [
                r["data"]["console"]["content"].get("text", "").strip()
                for r in first.records
                if r.get("event") == "console"
            ].count("selection ['banana']") == 2
            async with model_stream(app, base) as late:
                assert late.names() == ["model", "ready"]
                assert late.records[0]["data"]["model"] == model

            await run_cells(app, base, first, cells, "replace-table")
            stale = await finished(
                app,
                "POST",
                path,
                headers=key("stale"),
                body=json.dumps({"message": call}).encode(),
            )
            assert stale.status == 404, stale.body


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
        [model] = [
            r["data"]["model"]
            for r in stream.records
            if r.get("event") == "model"
        ]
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
                "messages": [],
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
                == "history ['hello']"
                for r in s.records
            ),
        )
        async with model_stream(app, base) as late:
            assert late.names() == ["model", "ready"]
            [message] = late.records[0]["data"]["model"]["state"]["value"][
                "messages"
            ]
            assert message["content"] == "hello"
