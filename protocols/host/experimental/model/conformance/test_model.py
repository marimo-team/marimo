# Copyright 2026 Marimo. All rights reserved.
"""Check snapshot and occurrence frames against the experimental contract."""

import json
from collections import defaultdict
from collections.abc import AsyncIterator
from pathlib import Path

from contract import frames, openapi
from jsonschema import Draft202012Validator, FormatChecker

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


async def lines() -> AsyncIterator[str]:
    for line in (FIXTURES / "notebook-events.sse").read_text().splitlines():
        yield line


async def test_model_request_sequences() -> None:
    validator = Draft202012Validator(
        {
            "$ref": "#/components/schemas/NotebookStreamEvent",
            "components": openapi(experimental=True)["components"],
        },
        format_checker=FormatChecker(),
    )
    snapshot = True
    exchanges: dict[tuple[str, str], list[str]] = defaultdict(list)
    async for frame in frames(lines()):
        data = json.loads(frame.data)
        event = {"event": frame.event, "data": data}
        if frame.id is not None:
            event["id"] = frame.id
        validator.validate(event)
        if frame.event == "ready":
            snapshot = False
        elif snapshot:
            assert frame.event == "model"
            assert frame.id is None
            assert "time" not in data
        elif key := data.get("request_id"):
            model_id = (
                data["id"]
                if frame.event == "model.removed"
                else next(
                    data[field]["id"]
                    for field in ("request", "model", "update", "message")
                    if field in data
                )
            )
            exchanges[model_id, key].append(frame.event)

    requested = [
        events
        for events in exchanges.values()
        if events[0].endswith(".requested")
    ]
    assert requested == [
        ["model.update.requested", "model", "model.update"],
        ["model.update.requested", "model.update"],
        ["model.update.requested", "model.update"],
        ["model.send.requested", "model.message"],
        ["model.send.requested", "model.message"],
    ]
