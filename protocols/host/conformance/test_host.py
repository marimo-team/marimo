# Copyright 2026 Marimo. All rights reserved.
"""Check a running host through the public HTTP and SSE interface."""

from __future__ import annotations

import asyncio
from itertools import groupby
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import pytest
from contract import (
    accepted,
    check_execution_item_owners,
    document_state,
    ended,
    objects,
    problem,
)


def notebook_path(notebook):
    return f"/notebooks/{quote(notebook['id'], safe='')}"


def require(notebook, *operations: str):
    missing = set(operations) - set(notebook["operations"])
    if missing:
        pytest.skip(f"notebook does not offer {', '.join(sorted(missing))}")


def live(frame, key):
    assert frame.id, "live event has no cursor"
    message = frame.message()
    assert message.get("time"), "live event has no timestamp"
    assert message.get("request_id") == key, "event has the wrong request_id"
    return message


async def test_required_operations(catalog, pytestconfig):
    available = set(objects(catalog, "host")[0]["operations"])
    assert set(pytestconfig.getoption("--require-operation")) <= available


@pytest.mark.parametrize("authorization", ["", "Bearer wrong-token"])
async def test_security_token(host, authorization):
    response = await host.request(
        "GET", "/events", headers={"Authorization": authorization}
    )
    problem(response, 401, "unauthorized")


async def test_security_cookie(host, record):
    response = await host.request(
        "GET",
        "/events",
        headers={"Authorization": "", "Cookie": f"token={record['token']}"},
    )
    problem(response, 401, "unauthorized")


async def test_security_cors(host):
    response = await host.request(
        "OPTIONS",
        "/events",
        headers={
            "Origin": "https://example.invalid",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        },
    )
    assert "access-control-allow-origin" not in response.headers
    async with host.watch(
        headers={"Origin": "https://example.invalid"}
    ) as watch:
        await watch.ready()


async def test_unknown_route(host):
    problem(
        await host.request("GET", "/conformance-missing-route"),
        404,
        "not-found",
    )


async def test_catalog_snapshot(catalog):
    events = [frame for frame in catalog if frame.comment is None]
    assert events[0].event == "host"
    assert events[-1].event == "ready"
    assert events[-1].id
    assert len(objects(catalog, "host")) == 1
    projects, notebooks = set(), set()
    for frame in events[:-1]:
        assert frame.id is None, "snapshot event has an id"
        message = frame.message()
        if frame.event == "project":
            projects.add(message["project"]["id"])
        elif frame.event == "notebook":
            notebook = message["notebook"]
            assert notebook["project_id"] in projects
            notebooks.add(notebook["id"])
        elif frame.event in ("runtime", "attachment"):
            assert message[frame.event]["notebook_id"] in notebooks


async def test_stream_types_filter(host):
    snapshot = await host.snapshot(params={"kinds": "runtime"})
    assert {frame.event for frame in snapshot if frame.comment is None} <= {
        "runtime",
        "ready",
    }


async def test_stream_resume(host, catalog):
    cursor = catalog[-1].id
    resumed = await host.snapshot(headers={"Last-Event-ID": cursor})
    events = [frame for frame in resumed if frame.comment is None]
    assert events[-1].id
    if events[0].event == "reset":
        assert events[0].id is None
        assert all(frame.id is None for frame in events[1:-1])
        assert events[1].event == "host"
    else:
        assert all(frame.id for frame in events), (
            "resume sent a snapshot without reset"
        )


async def test_stream_ping(host, pytestconfig):
    if not pytestconfig.getoption("--slow"):
        pytest.skip("pass --slow to wait for idle pings")
    # Filter out attachments caused by other stream checks.
    async with host.watch(params={"kinds": "host"}, timeout=20) as watch:
        await watch.ready()
        watch.timeout = 20
        await watch.until(lambda frame: frame.comment == "ping")


async def test_notebook_document(host, catalog):
    notebooks = objects(catalog, "notebook")
    if not notebooks:
        pytest.skip("host has no notebooks")
    path = notebook_path(notebooks[0])
    snapshot = await host.snapshot(path + "/events")
    document_state(snapshot)
    check_execution_item_owners(snapshot)
    assert objects(snapshot, "attachment"), "notebook stream has no attachment"
    filtered = await host.snapshot(
        path + "/events", params={"kinds": "cell,document"}
    )
    assert {f.event for f in filtered if f.comment is None} <= {
        "cell",
        "document",
        "ready",
    }
    document_state(filtered)


async def test_create_duplicate_replay_and_missing_key(host, scratch):
    body = {key: scratch[key] for key in ("project_id", "name")}
    if scratch["path"] is not None:
        body["path"] = scratch["path"]
        problem(
            await host.request("POST", "/notebooks", json=body),
            409,
            "conflict",
        )
    problem(
        await host.request("POST", "/notebooks", key="", json=body),
        400,
        "invalid-request",
    )
    # Replay a mutation of our scratch notebook, so cleanup always owns it.
    require(scratch, "notebook.update")
    key = uuid4().hex
    path = notebook_path(scratch)
    first = await host.request(
        "PATCH", path, key=key, json={"name": "conformance-renamed"}
    )
    second = await host.request(
        "PATCH", path, key=key, json={"name": "conformance-renamed"}
    )
    assert accepted(first, 200, "Notebook") == accepted(
        second, 200, "Notebook"
    )
    problem(
        await host.request("PATCH", path, key=key, json={"name": "different"}),
        409,
        "conflict",
    )


def create_cell(cell_id, code):
    return {"kind": "create_cell", "cell": {"id": cell_id, "code": code}}


def replace_cell(cell_id, code, base_etag):
    return {
        "kind": "replace_cell",
        "base_etag": base_etag,
        "cell": {"id": cell_id, "code": code},
    }


async def edit(host, path, changes, **kwargs: Any):
    return await host.request(
        "POST", path + "/edits", json={"changes": changes}, **kwargs
    )


async def test_edit_atomicity_and_conflicts(host, scratch):
    require(scratch, "notebook.edit")
    path = notebook_path(scratch)
    key = uuid4().hex
    async with host.watch(path + "/events") as watch:
        await watch.ready()
        answer = accepted(
            await edit(host, path, [create_cell("check_a", "x = 1")], key=key),
            200,
            "EditResponse",
        )
        events = await watch.until(
            lambda f: (
                f.event == "document" and f.message().get("request_id") == key
            )
        )
        group = [f for f in events if f.comment is None][-2:]
        assert [f.event for f in group] == ["cell", "document"]
        cell = live(group[0], key)["cell"]
        assert cell["id"] == "check_a"
        assert cell["etag"] == answer["cells"]["check_a"]["etag"]
        assert live(group[1], key)["document"] == answer["document"]
    before, cells = document_state(await host.snapshot(path + "/events"))
    # A valid change followed by a stale one must apply neither.
    response = await edit(
        host,
        path,
        [
            create_cell("check_b", "y = 2"),
            replace_cell("check_a", "x = 3", "stale"),
        ],
    )
    stale = problem(response, 412, "precondition-failed")
    assert stale["index"] == 1
    assert stale["cell"] == cells["check_a"]
    assert stale["document"] == before
    after, after_cells = document_state(await host.snapshot(path + "/events"))
    assert (after, after_cells) == (before, cells)
    problem(
        await edit(
            host, path, [{"kind": "set_order", "base_etag": "*", "order": []}]
        ),
        400,
        "invalid-request",
    )
    assert document_state(await host.snapshot(path + "/events")) == (
        before,
        cells,
    )


async def test_concurrent_edits(host, scratch):
    require(scratch, "notebook.edit")
    path = notebook_path(scratch)
    responses = await asyncio.gather(
        edit(host, path, [create_cell("check_a", "x = 1")]),
        edit(host, path, [create_cell("check_b", "y = 2")]),
    )
    for response in responses:
        accepted(response, 200, "EditResponse")
    _, cells = document_state(await host.snapshot(path + "/events"))
    assert {"check_a", "check_b"} <= cells.keys()


async def test_save(host, scratch):
    require(scratch, "notebook.edit", "notebook.save")
    path = notebook_path(scratch)
    answer = accepted(
        await edit(host, path, [create_cell("check_a", "x = 1")]),
        200,
        "EditResponse",
    )
    response = await host.request(
        "POST",
        path + "/save",
        json={},
        headers={"If-Match": answer["document"]["etag"]},
    )
    saved = accepted(response, 200, "EditResponse")["document"]
    assert saved["saved_etag"] == saved["etag"]
    stale = problem(
        await host.request(
            "POST", path + "/save", json={}, headers={"If-Match": "stale"}
        ),
        412,
        "precondition-failed",
    )
    assert (stale["index"], stale["cell"]) == (0, None)
    assert stale["document"] == saved


async def test_no_runtime(host, scratch):
    require(scratch, "runtime.execute")
    problem(
        await host.request(
            "POST",
            notebook_path(scratch) + "/runtime/execute",
            json={"code": "1"},
        ),
        409,
        "no-runtime",
    )


async def start(host, path, watch):
    key = uuid4().hex
    response = await host.request("PUT", path + "/runtime", json={}, key=key)
    if response.status_code == 409 and response.json().get(
        "type", ""
    ).endswith("decision-required"):
        pytest.skip("runtime requires a user decision")
    runtime = accepted(response, 202, "Runtime")
    assert runtime["state"]["status"] == "starting"
    events = await watch.until(
        lambda f: (
            f.event == "runtime"
            and f.message()["runtime"]["id"] == runtime["id"]
            and f.message()["runtime"]["state"]["status"] in ("ready", "ended")
        )
    )
    assert events[-1].message()["runtime"]["state"]["status"] == "ready"
    live(events[-1], key)
    return runtime


async def finish_run(watch, run, key, outcome):
    events = await watch.until(
        lambda f: (
            f.event == "run"
            and f.message()["run"]["id"] == run["id"]
            and f.message()["run"]["state"]["status"] == "completed"
        )
    )
    executions = {}
    for frame in events:
        if frame.event == "execution":
            execution = frame.message()["execution"]
            if execution["run_id"] == run["id"]:
                live(frame, key)
                executions[execution["id"]] = execution
    assert executions, "run completed without executions"
    assert all(
        e["state"]["status"] == "completed" for e in executions.values()
    ), "run completed before its executions"
    assert live(events[-1], key)["run"]["state"]["outcome"]["kind"] == outcome
    return events, list(executions.values())


@pytest.mark.parametrize(
    ("code", "outcome", "kind"),
    [
        ('print("conformance")', "succeeded", "succeeded"),
        ("raise RuntimeError('conformance')", "failed", "failed"),
    ],
)
async def test_run(host, scratch, code, outcome, kind):
    require(scratch, "runtime.start", "runtime.stop", "runtime.execute")
    path = notebook_path(scratch)
    async with host.watch(path + "/events") as watch:
        await watch.ready()
        await start(host, path, watch)
        key = uuid4().hex
        run = accepted(
            await host.request(
                "POST", path + "/runtime/execute", json={"code": code}, key=key
            ),
            202,
            "Run",
        )
        assert run["state"]["status"] in ("queued", "running")
        assert run["id"] != key
        events, executions = await finish_run(watch, run, key, outcome)
        assert run["origin"] == {"kind": "code", "code": code}
        assert all(e["cell_id"] is None for e in executions)
        assert executions[-1]["state"]["outcome"]["kind"] == kind
        if kind == "succeeded":
            assert "conformance" in "".join(
                item["content"]["text"] for item in objects(events, "console")
            )
        replay = accepted(
            await host.request(
                "POST", path + "/runtime/execute", json={"code": code}, key=key
            ),
            202,
            "Run",
        )
        assert replay["id"] == run["id"]
        assert replay["state"]["status"] == "completed"


async def test_runtime_lifecycle(host, scratch):
    require(scratch, "runtime.start", "runtime.stop", "runtime.restart")
    path = notebook_path(scratch)
    async with host.watch(path + "/events") as watch:
        await watch.ready()
        runtime = await start(host, path, watch)
        existing = accepted(
            await host.request("PUT", path + "/runtime", json={}),
            200,
            "Runtime",
        )
        assert existing["id"] == runtime["id"]
        problem(await host.request("DELETE", path), 409, "conflict")
        key = uuid4().hex
        replacement = accepted(
            await host.request("POST", path + "/runtime/restart", key=key),
            202,
            "Runtime",
        )
        assert replacement["id"] != runtime["id"]
        assert replacement["state"]["status"] == "starting"
        events = await watch.until(
            lambda f: (
                f.event == "runtime"
                and f.message()["runtime"]["id"] == replacement["id"]
                and f.message()["runtime"]["state"]["status"]
                in ("ready", "ended")
            )
        )
        restart_events = [
            frame
            for frame in events
            if frame.event in ("runtime", "runtime.removed")
            and frame.message().get("request_id") == key
        ]
        transitions = [
            (
                f.event,
                f.message().get("runtime", {}).get("state", {}).get("status"),
            )
            for f in restart_events
        ]
        assert [transition for transition, _ in groupby(transitions)] == [
            ("runtime", "stopping"),
            ("runtime", "ended"),
            ("runtime.removed", None),
            ("runtime", "starting"),
            ("runtime", "ready"),
        ]
        for frame in restart_events:
            live(frame, key)
        key = uuid4().hex
        accepted(
            await host.request("DELETE", path + "/runtime", key=key),
            202,
            "Runtime",
        )
        events = await watch.until(ended)
        stopped = live(events[-1], key)["runtime"]
        assert stopped["id"] == replacement["id"]
        assert stopped["state"]["outcome"] == {"kind": "stopped"}


async def test_run_cells(host, scratch):
    require(
        scratch,
        "notebook.edit",
        "runtime.start",
        "runtime.stop",
        "runtime.run",
    )
    path = notebook_path(scratch)
    answer = accepted(
        await edit(host, path, [create_cell("check_a", "x = 1")]),
        200,
        "EditResponse",
    )
    async with host.watch(path + "/events") as watch:
        await watch.ready()
        await start(host, path, watch)
        key = uuid4().hex
        run = accepted(
            await host.request(
                "POST",
                path + "/runtime/runs",
                key=key,
                json={
                    "cells": [
                        {
                            "id": "check_a",
                            "etag": answer["cells"]["check_a"]["etag"],
                        }
                    ]
                },
            ),
            202,
            "Run",
        )
        _, executions = await finish_run(watch, run, key, "succeeded")
        assert any(e["cell_id"] == "check_a" for e in executions)
        check_execution_item_owners(await host.snapshot(path + "/events"))
        response = await host.request(
            "POST",
            path + "/runtime/runs",
            json={"cells": [{"id": "check_a", "etag": "stale"}]},
        )
        stale = problem(response, 412, "precondition-failed")
        assert stale["index"] == 0
        assert stale["cell"] is not None, "run lost the cell from the document"
        assert stale["cell"]["id"] == "check_a"
        assert stale["document"] == answer["document"]


@pytest.mark.parametrize("operation", ["interrupt", "cancel"])
async def test_interrupt_and_cancel_have_different_queue_scope(
    host, scratch, operation
):
    require(scratch, "runtime.start", "runtime.stop", "runtime.execute")
    assert {"runtime.interrupt", "runtime.cancel"} <= set(
        scratch["operations"]
    )
    path = notebook_path(scratch)
    async with host.watch(path + "/events") as watch:
        await watch.ready()
        await start(host, path, watch)
        key = uuid4().hex
        run = accepted(
            await host.request(
                "POST",
                path + "/runtime/execute",
                key=key,
                json={"code": "import time\ntime.sleep(60)"},
            ),
            202,
            "Run",
        )
        await watch.until(
            lambda f: (
                f.event == "execution"
                and f.message()["execution"]["run_id"] == run["id"]
                and f.message()["execution"]["state"]["status"] == "running"
            )
        )
        queued_key = uuid4().hex
        queued = accepted(
            await host.request(
                "POST",
                path + "/runtime/execute",
                key=queued_key,
                json={"code": "pass"},
            ),
            202,
            "Run",
        )
        assert queued["id"] != run["id"]
        assert queued["state"] == {"status": "queued"}
        if operation == "interrupt":
            method, endpoint, schema = (
                "POST",
                path + "/runtime/interrupt",
                "Runtime",
            )
        else:
            method, endpoint, schema = (
                "DELETE",
                path + "/runtime/runs/" + quote(run["id"], safe=""),
                "Run",
            )
        control_key = uuid4().hex
        receipt = accepted(
            await host.request(method, endpoint, key=control_key), 202, schema
        )
        assert receipt["id"] == (
            run["runtime_id"] if operation == "interrupt" else run["id"]
        )
        completed = {}

        def both_completed(frame):
            if frame.event == "run":
                record = frame.message()["run"]
                if record["state"]["status"] == "completed":
                    completed[record["id"]] = record
            return run["id"] in completed and queued["id"] in completed

        # Either run may publish its terminal event first.
        events = await watch.until(both_completed)
        assert completed[run["id"]]["state"]["outcome"]["kind"] == "cancelled"
        assert completed[queued["id"]]["state"]["outcome"]["kind"] == (
            "cancelled" if operation == "interrupt" else "succeeded"
        )
        executions = objects(events, "execution")
        active_executions = {
            e["id"]: e for e in executions if e["run_id"] == run["id"]
        }
        assert active_executions
        assert all(
            e["state"]["status"] == "completed"
            and e["state"]["outcome"]["kind"] == "cancelled"
            for e in active_executions.values()
        )
        if operation == "interrupt":
            # The queued run may leave an execution, but it never started.
            assert not any(
                e["run_id"] == queued["id"]
                and e["state"].get("started_at") is not None
                for e in executions
            )
            assert (
                accepted(
                    await host.request(method, endpoint, key=control_key),
                    202,
                    schema,
                )
                == receipt
            )
        else:
            problem(await host.request(method, endpoint), 409, "conflict")


async def test_cancel_queued_run_leaves_other_runs_untouched(host, scratch):
    require(scratch, "runtime.start", "runtime.stop", "runtime.execute")
    assert "runtime.cancel" in scratch["operations"]
    path = notebook_path(scratch)
    async with host.watch(path + "/events") as watch:
        await watch.ready()
        await start(host, path, watch)
        active_key = uuid4().hex
        active = accepted(
            await host.request(
                "POST",
                path + "/runtime/execute",
                key=active_key,
                json={"code": "import time\ntime.sleep(60)"},
            ),
            202,
            "Run",
        )
        await watch.until(
            lambda f: (
                f.event == "execution"
                and f.message()["execution"]["run_id"] == active["id"]
                and f.message()["execution"]["state"]["status"] == "running"
            )
        )
        queued = accepted(
            await host.request(
                "POST", path + "/runtime/execute", json={"code": "pass"}
            ),
            202,
            "Run",
        )
        next_key = uuid4().hex
        successor = accepted(
            await host.request(
                "POST",
                path + "/runtime/execute",
                key=next_key,
                json={"code": "pass"},
            ),
            202,
            "Run",
        )
        assert queued["state"] == successor["state"] == {"status": "queued"}
        endpoint = path + "/runtime/runs/" + quote(queued["id"], safe="")
        assert (
            accepted(await host.request("DELETE", endpoint), 202, "Run")["id"]
            == queued["id"]
        )
        events = await watch.until(
            lambda f: (
                f.event == "run"
                and f.message()["run"]["id"] == queued["id"]
                and f.message()["run"]["state"]["status"] == "completed"
            )
        )
        assert (
            events[-1].message()["run"]["state"]["outcome"]["kind"]
            == "cancelled"
        )
        # The queued run may leave an execution, but it never started.
        assert not any(
            e["run_id"] == queued["id"]
            and e["state"].get("started_at") is not None
            for e in objects(events, "execution")
        )
        assert not any(
            r["id"] in (active["id"], successor["id"])
            and r["state"]["status"] == "completed"
            for r in objects(events, "run")
        )
        problem(await host.request("DELETE", endpoint), 409, "conflict")
        accepted(
            await host.request(
                "DELETE",
                path + "/runtime/runs/" + quote(active["id"], safe=""),
            ),
            202,
            "Run",
        )
        await finish_run(watch, active, active_key, "cancelled")
        await finish_run(watch, successor, next_key, "succeeded")


async def test_idle_interrupt_does_not_arm_future_work(host, scratch):
    require(scratch, "runtime.start", "runtime.stop", "runtime.execute")
    assert "runtime.interrupt" in scratch["operations"]
    path = notebook_path(scratch)
    async with host.watch(path + "/events") as watch:
        await watch.ready()
        runtime = await start(host, path, watch)
        receipt = accepted(
            await host.request("POST", path + "/runtime/interrupt"),
            202,
            "Runtime",
        )
        assert receipt["id"] == runtime["id"]
        assert receipt["state"]["status"] == "ready"
        key = uuid4().hex
        run = accepted(
            await host.request(
                "POST",
                path + "/runtime/execute",
                key=key,
                json={"code": "pass"},
            ),
            202,
            "Run",
        )
        await finish_run(watch, run, key, "succeeded")
