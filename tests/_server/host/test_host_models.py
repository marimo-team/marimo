# Copyright 2026 Marimo. All rights reserved.
"""Widget interactions through a live host and kernel."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import msgspec

from marimo._core import protocol
from tests._server.host.drive import finished, wait_for
from tests._server.host.live import key
from tests._server.host.staleness import read_events
from tests._server.host.test_host_staleness import client

if TYPE_CHECKING:
    from pathlib import Path

    from tests._server.host.drive import Response
    from tests._server.host.test_host_staleness import Client


def slider_model(records: list[dict[str, Any]]) -> protocol.Model:
    [model] = [
        r["data"]["model"] for r in records if r.get("event") == "model"
    ]
    return msgspec.convert(model, type=protocol.Model)


async def write(
    c: Client, model: protocol.Model, token: str, value: float | str
) -> Response:
    return await finished(
        c.app,
        "PATCH",
        f"/notebooks/{c.notebook_id}/models/{model.id}",
        headers=key(token),
        body=msgspec.json.encode({"state": {"value": value}}),
    )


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
        model = slider_model(c.events.records)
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
        assert unchanged.json() == {"state": {"value": 1}, "patched": False}
        assert slider_model(await read_events(c.app, c.notebook_id)) == model

        response = await write(c, model, "move", 2)
        assert response.status == 200, response.body
        assert response.json() == {"state": {"value": 2}, "patched": True}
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
        assert patch["patch"] == {"id": model.id, "state": {"value": 2}}
        assert any(
            r.get("event") == "output"
            and r["data"].get("request_id") == "move"
            and r["data"]["output"]["media"]["data"] == "<b>6 [6]</b>"
            for r in c.events.records
        )
        fresh = slider_model(await read_events(c.app, c.notebook_id))
        assert fresh == msgspec.structs.replace(model, state={"value": 2})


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
        old = slider_model(c.events.records)
        await c.run("slider")
        assert (await write(c, old, "move-old", 7)).status == 200
        await c.run(code="assert alias.value == 7 and s.value == 0")
        assert "model.removed" not in c.events.names()

        # The stale display still refers to the old slider.
        await c.run("alias")
        current = slider_model(await read_events(c.app, c.notebook_id))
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
        model = slider_model(c.events.records)
        response = await write(c, model, "move", 7.25)
        assert response.status == 200
        assert response.json() == {"state": {"value": 7.25}, "patched": True}
        await c.edit("output", "42")
        await c.run("output")
        assert (await write(c, model, "stale", 5)).status == 404
