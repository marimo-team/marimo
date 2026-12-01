# Copyright 2026 Marimo. All rights reserved.
"""Shared wire examples and regression checks for the conformance probes."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from contract import (
    ROOT,
    SPEC,
    Frame,
    Host,
    Watch,
    check_execution_item_owners,
    document_state,
    frames,
    validate,
)
from jsonschema import Draft202012Validator, ValidationError

FIXTURES = ROOT / "fixtures"
MODELS = {
    "record.json": "HostRecord",
    "cell.json": "Cell",
    "cell-withheld.json": "Cell",
    "edit.json": "EditRequest",
    "stale-edit-request.json": "EditRequest",
    "edit-response.json": "EditResponse",
    "execution-restored.json": "Execution",
    "execute-request.json": "ExecuteRequest",
    "run-cells-request.json": "RunRequest",
    "input-reply-request.json": "InputReplyRequest",
    "input-reply-response.json": "Input",
    "interrupt-runtime-response.json": "Runtime",
}


async def lines(text):
    for line in text.splitlines():
        yield line


def test_schemas_are_valid():
    for schema in SPEC["components"]["schemas"].values():
        Draft202012Validator.check_schema(schema)


@pytest.mark.parametrize(
    "path", sorted(FIXTURES.rglob("*.json")), ids=lambda p: p.name
)
def test_json_examples(path):
    validate(
        "Problem" if path.parent.name == "problems" else MODELS[path.name],
        json.loads(path.read_text()),
    )


@pytest.mark.parametrize(
    ("name", "field"),
    [
        ("precondition-failed", "index"),
        ("precondition-failed", "cell"),
        ("precondition-failed", "document"),
        ("decision-required", "decisions"),
    ],
)
def test_problem_variants_require_their_payload(name, field):
    value = json.loads((FIXTURES / "problems" / f"{name}.json").read_text())
    del value[field]
    with pytest.raises(ValidationError):
        validate("Problem", value)


def test_precondition_problem_has_a_fixed_status_and_nullable_cell():
    value = json.loads(
        (FIXTURES / "problems/precondition-failed.json").read_text()
    )
    value["cell"] = None
    validate("Problem", value)
    value["status"] = 409
    with pytest.raises(ValidationError):
        validate("Problem", value)


@pytest.mark.parametrize(
    "path", sorted(FIXTURES.glob("*.sse")), ids=lambda p: p.name
)
async def test_stream_examples(path):
    found = [frame async for frame in frames(lines(path.read_text()))]
    assert found
    for frame in found:
        if frame.comment is None:
            frame.message()


async def test_sse_preserves_multiline_data_comments_and_explicit_ids():
    stream = ": ping\r\nid: 7\r\nevent: future\r\ndata: one\r\ndata:  two\r\n\r\nevent: ready\ndata: {}\n\n"
    assert [frame async for frame in frames(lines(stream))] == [
        Frame(comment="ping"),
        Frame(event="future", data="one\n two", id="7"),
        Frame(event="ready", data="{}"),
    ]


@pytest.mark.parametrize(
    ("event", "known"),
    [
        ("output.removed", False),
        ("execution.removed", True),
        ("console.removed", True),
        ("variable.removed", True),
        ("input.removed", False),
        ("document.removed", False),
        ("host.removed", False),
    ],
)
async def test_only_declared_removal_events_require_a_removed_message(
    event, known
):
    stream = f"event: {event}\ndata: {{}}\n\nevent: ready\ndata: {{}}\n\n"
    watch = Watch(frames(lines(stream)), timeout=1)
    if known:
        with pytest.raises(ValidationError, match="'id' is a required"):
            await watch.ready()
    else:
        assert [frame.event for frame in await watch.ready()] == [
            event,
            "ready",
        ]


def test_required_nullable_fields_and_future_fields():
    value = json.loads((FIXTURES / "execution-restored.json").read_text())
    validate("Execution", {**value, "future_field": True})
    for field in ("run_id", "runtime_id", "caused_by_id"):
        missing = {key: item for key, item in value.items() if key != field}
        with pytest.raises(ValidationError):
            validate("Execution", missing)
        with pytest.raises(ValidationError):
            validate("Execution", {**value, field: ""})


def test_cell_source_is_required_but_nullable_only_in_records():
    cell = json.loads((FIXTURES / "cell.json").read_text())
    for code in (None, "", cell["code"]):
        validate("Cell", {**cell, "code": code})
    missing = {key: value for key, value in cell.items() if key != "code"}
    with pytest.raises(ValidationError):
        validate("Cell", missing)
    for value in ({"id": cell["id"]}, {"id": cell["id"], "code": None}):
        with pytest.raises(ValidationError):
            validate("CellInput", value)
    validate("CellInput", {"id": cell["id"], "code": ""})


async def test_document_checker_accepts_withheld_source():
    snapshot = []
    async for frame in frames(
        lines((FIXTURES / "notebook-events.sse").read_text())
    ):
        if frame.event == "ready":
            break
        snapshot.append(frame)
    document, cells = document_state(snapshot)
    for frame in snapshot:
        if frame.event == "cell":
            message = frame.message()
            message["cell"]["code"] = None
            frame.data = json.dumps(message)
    assert document_state(snapshot) == (
        document,
        {key: {**cell, "code": None} for key, cell in cells.items()},
    )


async def test_document_checker_accepts_cells_before_or_after_the_document():
    snapshot = []
    async for frame in frames(
        lines((FIXTURES / "notebook-events.sse").read_text())
    ):
        if frame.event == "ready":
            break
        snapshot.append(frame)
    document_first = sorted(
        snapshot, key=lambda frame: frame.event != "document"
    )
    assert document_state(document_first) == document_state(snapshot)


async def test_snapshot_items_can_precede_their_execution():
    stream = (FIXTURES / "items-before-execution.sse").read_text()
    snapshot = await Watch(frames(lines(stream)), timeout=1).ready()
    check_execution_item_owners(snapshot)
    parent_first = sorted(
        snapshot, key=lambda frame: frame.event != "execution"
    )
    check_execution_item_owners(parent_first)
    for kind in ("output", "console", "input", "variable"):
        missing_owner = [f for f in snapshot if f.event in (kind, "ready")]
        with pytest.raises(
            AssertionError, match=rf"{kind} .*missing execution e12"
        ):
            check_execution_item_owners(missing_owner)


async def test_stalled_response_headers_have_a_deadline():
    async def stalled(_request):
        await asyncio.Event().wait()

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1/", transport=httpx.MockTransport(stalled)
    ) as client:
        host = Host(client, timeout=0.01)
        with pytest.raises(TimeoutError):
            async with host.watch():
                pytest.fail("stalled headers should time out")


async def test_pings_do_not_extend_a_wait_for_ready():
    async def pings():
        while True:
            await asyncio.sleep(0)
            yield Frame(comment="ping")

    watch = Watch(pings(), timeout=0.01)
    with pytest.raises(TimeoutError):
        await watch.ready()


def test_code_fingerprints_are_opaque():
    cell = json.loads((FIXTURES / "cell.json").read_text())
    cell["code_fingerprint"] = "custom:v1:opaque"
    validate("Cell", cell)
    cell["code_fingerprint"] = ""
    with pytest.raises(ValidationError):
        validate("Cell", cell)


@pytest.mark.parametrize(
    "case",
    json.loads(
        (ROOT / "conformance/cases/execution-requests.json").read_text()
    ),
    ids=lambda case: f"{case['schema']}: {case['name']}",
)
def test_execution_requests(case):
    if case["valid"]:
        validate(case["schema"], case["body"])
    else:
        with pytest.raises(ValidationError):
            validate(case["schema"], case["body"])
