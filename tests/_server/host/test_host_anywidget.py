# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import base64
import json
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
    from pathlib import Path

SOURCE = """import marimo
app = marimo.App()

@app.cell
def _():
    import anywidget
    import traitlets
    import marimo as mo

    class _Counter(anywidget.AnyWidget):
        _esm = "export default {render() {}}"
        _css = "output { display: block }"
        count = traitlets.Int(0).tag(sync=True)
        blob = traitlets.Bytes(b"initial").tag(sync=True)

    _widget = _Counter()
    def _receive(widget, content, buffers):
        widget.send({"reply": content["sender"]}, buffers=buffers)
    _widget.on_msg(_receive)
    counter = mo.ui.anywidget(_widget)
    counter
    return (counter,)

@app.cell
def _(counter):
    print("Python count", counter.value["count"])
    return
"""


async def test_anywidget_round_trip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "marimo._server.host.model_calls.RPC_TIMEOUT_SECONDS", 0
    )
    pytest.importorskip("anywidget")
    async with open_host(tmp_path, SOURCE) as (app, notebook_id, events):
        base = f"/notebooks/{notebook_id}"
        cells = cell_ids(events)
        await run_cells(app, base, events, cells, "create")
        async with model_stream(app, base) as observer:
            [model] = [
                r["data"]["model"]
                for r in observer.records
                if r.get("event") == "model"
                and r["data"]["model"]["config"].get("esm")
            ]
            assert model["contract"] == "anywidget.v1"
            assert model["state"]["count"] == 0
            assert "_esm" not in model["state"]
            assert model["config"]["esm"]["hash"]
            assert any(
                f"object-id='{model['id']}'"
                in r["data"]["output"]["media"]["data"]
                for r in events.records
                if r.get("event") == "output"
                and r["data"]["output"].get("media", {}).get("mimetype")
                == "text/html"
            )
            url = f"{base}/models/{model['id']}"
            for value, outcome in [(4, "applied"), ("bad", "failed")]:
                response = await finished(
                    app,
                    "POST",
                    url + "/update",
                    headers=key(outcome),
                    body=json.dumps({"state": {"count": value}}).encode(),
                )
                assert response.status == 202, response.body
                update = await write_outcome(observer, outcome)
                assert update["outcome"] == outcome
                assert update["state"]["count"] == 4

            data = bytes(range(256))
            encoded = base64.b64encode(data).decode()
            for _ in range(2):
                response = await finished(
                    app,
                    "POST",
                    url + "/send",
                    headers=key("bytes"),
                    body=json.dumps(
                        {
                            "message": {
                                "contract": "marimo.custom.v1",
                                "content": {"sender": "script"},
                            },
                            "buffers": [encoded],
                        }
                    ).encode(),
                )
                assert response.status == 202, response.body
            await run_cells(app, base, events, [cells[1]], "barrier")
            [reply] = [
                r["data"]["message"]
                for r in events.records
                if r.get("event") == "model.message"
            ]
            assert reply == {
                "id": model["id"],
                "payload": {
                    "contract": "marimo.custom.v1",
                    "content": {"reply": "script"},
                },
                "buffers": [encoded],
            }
            assert base64.b64decode(reply["buffers"][0]) == data
            prints = [
                r["data"]["console"]["content"]["text"].strip()
                for r in events.records
                if r.get("event") == "console"
                and r["data"]["console"]["content"].get("kind") == "text"
            ]
            assert prints == [
                "Python count 0",
                "Python count 4",
                "Python count 4",
            ]
            async with model_stream(app, base) as late:
                assert "model.message" not in late.names()
                records = [
                    r["data"]["model"]
                    for r in late.records
                    if r.get("event") == "model"
                ]
                assert {m["contract"] for m in records} == {"anywidget.v1"}
                [record] = [m for m in records if m["id"] == model["id"]]
                assert record == {
                    **model,
                    "state": {**model["state"], "count": 4},
                }

            await run_cells(app, base, events, cells, "rerun")
            await wait_for(
                observer,
                lambda s: any(
                    r.get("event") == "model.removed"
                    and r["data"]["id"] == model["id"]
                    for r in s.records
                ),
            )
            stale = await finished(
                app,
                "POST",
                url + "/update",
                headers=key("stale"),
                body=b'{"state":{"count":2}}',
            )
            assert stale.status == 404


async def test_unwrapped_comm_lifetime(tmp_path: Path) -> None:
    pytest.importorskip("anywidget")
    source = """import marimo
app = marimo.App()

@app.cell
def _():
    import ipywidgets
    bare = ipywidgets.IntSlider(value=3)
    return (bare,)

@app.cell
def _(bare):
    bare.value = 7
    return

@app.cell
def _(bare):
    bare.close()
    return
"""
    async with open_host(tmp_path, source) as (app, notebook_id, events):
        base = f"/notebooks/{notebook_id}"
        cells = cell_ids(events)
        await run_cells(app, base, events, cells[:1], "open")
        async with model_stream(app, base) as observer:
            [bare] = [
                r["data"]["model"]
                for r in observer.records
                if r.get("event") == "model"
                and r["data"]["model"]["state"].get("_model_name")
                == "IntSliderModel"
            ]
            assert bare["config"] == {}
            assert bare["contract"] == "anywidget.v1"
            await run_cells(app, base, events, cells[1:2], "python")
            [updated] = [
                r["data"]
                for r in events.records
                if r.get("event") == "model.update"
                and r["data"]["update"]["id"] == bare["id"]
            ]
            assert updated.get("request_id") is None
            assert updated["update"]["state"]["value"] == 7
            await run_cells(app, base, events, cells[2:], "close")
            async with model_stream(app, base) as late:
                assert all(
                    r["data"]["model"]["id"] != bare["id"]
                    for r in late.records
                    if r.get("event") == "model"
                )
