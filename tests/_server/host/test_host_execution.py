# Copyright 2026 Marimo. All rights reserved.
"""Host commands executed by real sessions and kernels."""

from __future__ import annotations

import dataclasses
import json
from typing import TYPE_CHECKING, Any

import pytest
from msgspec.structs import replace

from marimo._core import protocol
from marimo._core.code import code_fingerprint
from marimo._runtime.commands import (
    CreateNotebookCommand,
    ExecuteCellCommand,
    UpdateUIElementCommand,
)
from marimo._session.notebook import AppFileManager
from marimo._session.requests import InstantiateNotebookRequest
from tests._server.host.drive import finished, request, wait_for
from tests._server.host.live import AUTH, key, open_host
from tests._server.host.staleness import Snapshot

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from starlette.applications import Starlette

    from tests._server.host.drive import Response


@pytest.fixture
def notebook_source(request: pytest.FixtureRequest) -> str:
    return getattr(
        request,
        "param",
        (
            "import marimo\napp = marimo.App()\n"
            "@app.cell\ndef _():\n    example = 7\n    return (example,)\n"
        ),
    )


def shown(events: Response, execution_id: str | None = None) -> Any:
    """The content of the last output item on the stream, or None."""
    contents = [
        r["data"]["output"]["media"]
        for r in events.records
        if r.get("event") == "output"
        and execution_id in (None, r["data"]["output"]["execution_id"])
    ]
    return contents[-1] if contents else None


@pytest.fixture
async def live_host(
    tmp_path: Path,
    notebook_source: str,
) -> AsyncIterator[tuple[Starlette, str, Response]]:
    async with open_host(tmp_path, notebook_source) as host:
        yield host


async def test_move_preserves_the_running_notebook(
    live_host: tuple[Starlette, str, Response], tmp_path: Path
) -> None:
    app, notebook_id, events = live_host
    host = app.state.host_context.bridge.host
    runtime = (await host.notebook(notebook_id)).runtime
    source, target = tmp_path / "notebook.py", tmp_path / "moved.py"
    session = next(iter(app.state.session_manager.sessions.values()))
    cells = list(session.app_file_manager.app.cell_manager.codes())

    moved = await finished(
        app,
        "PATCH",
        f"/notebooks/{notebook_id}",
        headers=key("move"),
        body=b'{"path":"moved.py"}',
    )
    assert moved.status == 200
    assert (moved.json()["id"], moved.json()["path"]) == (
        notebook_id,
        "moved.py",
    )
    assert not source.exists()
    assert list(AppFileManager(str(target)).app.cell_manager.codes()) == cells
    assert session.app_file_manager.path == str(target)
    assert (await host.notebook(notebook_id)).runtime == runtime

    accepted = await finished(
        app,
        "POST",
        f"/notebooks/{notebook_id}/runtime/execute",
        headers=key("after-move"),
        body=b'{"code":"6 * 7"}',
    )
    assert accepted.status == 202
    await wait_for(
        events,
        lambda response: any(
            r.get("data", {}).get("run", {}).get("state", {}).get("status")
            == "completed"
            for r in response.records
        ),
    )
    [outcome] = [
        r["data"]["execution"]["state"]["outcome"]
        for r in events.records
        if r.get("data", {})
        .get("execution", {})
        .get("state", {})
        .get("status")
        == "completed"
    ]
    assert outcome == {"kind": "succeeded"}
    assert shown(events) == {
        "mimetype": "text/html",
        "data": "<pre class='text-xs'>42</pre>",
    }


@pytest.mark.parametrize(
    ("code", "kind", "name", "value"),
    [
        (
            "print('hello')\nimport marimo as mo\nmo.Html('<b>9</b>')",
            "value",
            None,
            "<b>9</b>",
        ),
        ("", "value", None, None),
        ("if !!!", "failed", None, None),
        ("1 / 0", "failed", "ZeroDivisionError", None),
        ("input('hello')", "failed", "EOFError", None),
    ],
)
async def test_scratch_outcomes_from_the_kernel(
    live_host: tuple[Starlette, str, Response],
    code: str,
    kind: str,
    name: str | None,
    value: str | None,
) -> None:
    app, notebook_id, events = live_host
    accepted = await finished(
        app,
        "POST",
        f"/notebooks/{notebook_id}/runtime/execute",
        headers=key("run"),
        body=json.dumps({"code": code}).encode(),
    )
    assert accepted.status == 202
    await wait_for(
        events,
        lambda response: any(
            r.get("data", {}).get("run", {}).get("state", {}).get("status")
            == "completed"
            for r in response.records
        ),
    )
    [execution] = [
        r["data"]["execution"]
        for r in events.records
        if r.get("data", {})
        .get("execution", {})
        .get("state", {})
        .get("status")
        == "completed"
    ]
    outcome = execution["state"]["outcome"]
    assert accepted.json()["origin"] == {"kind": "code", "code": code}
    assert execution["code_fingerprint"]
    assert execution["runtime_id"] is not None
    assert execution["caused_by_id"] is None
    if kind == "value":
        assert outcome == {"kind": "succeeded"}
        assert shown(events) == (
            None if value is None else {"mimetype": "text/html", "data": value}
        )
        if value is not None:
            assert "hello\n" == "".join(
                r["data"]["console"]["content"]["text"]
                for r in events.records
                if r.get("event") == "console"
            )
    else:
        assert (
            outcome["kind"],
            outcome["error"]["kind"],
            outcome["error"]["name"],
        ) == (
            "failed",
            "invalid-syntax" if name is None else "exception",
            name,
        )
        assert outcome["error"]["message"]


async def test_cell_runs_preserve_order_with_later_deletions(
    live_host: tuple[Starlette, str, Response],
) -> None:
    app, notebook_id, events = live_host
    notebook = await app.state.host_context.bridge.host.notebook(notebook_id)
    cell = next(iter(notebook.document))
    session = next(iter(app.state.session_manager.sessions.values()))
    runs = f"/notebooks/{notebook_id}/runtime/runs"
    execute = f"/notebooks/{notebook_id}/runtime/execute"
    body = json.dumps({"cells": [{"id": cell.id, "etag": cell.etag}]}).encode()

    async def completed(response: Response) -> None:
        assert response.status == 202, response.body
        await wait_for(
            events,
            lambda stream: any(
                r.get("data", {}).get("run", {}).get("id")
                == response.json()["id"]
                and r["data"]["run"]["state"]["status"] == "completed"
                for r in stream.records
            ),
        )

    await completed(
        await finished(app, "POST", runs, headers=key("warm"), body=body)
    )
    # A scratch client must not let a later edit overtake an accepted cell run.
    async with session.scratchpad_lock:
        accepted = await finished(
            app, "POST", runs, headers=key("run"), body=body
        )
        assert accepted.status == 202, accepted.body
        change = {"kind": "delete_cell", "id": cell.id, "base_etag": "*"}
        edited = await finished(
            app,
            "POST",
            f"/notebooks/{notebook_id}/edits",
            headers=key("edit"),
            body=json.dumps({"changes": [change]}).encode(),
        )
        assert edited.status == 200, edited.body
    await completed(accepted)

    assertion = f"assert {cell.id!r} not in _graph.cells"
    checked = await finished(
        app,
        "POST",
        execute,
        headers=key("check-graph"),
        body=json.dumps(
            {
                "code": "from marimo._runtime.context import get_context as _ctx\n"
                "_graph = _ctx().graph\n" + assertion
            }
        ).encode(),
    )
    await completed(checked)
    assert (
        next(
            r["data"]["run"]["state"]["outcome"]["kind"]
            for r in reversed(events.records)
            if r.get("data", {}).get("run", {}).get("id")
            == checked.json()["id"]
        )
        == "succeeded"
    )
    assert notebook.document.cell(cell.id) is None


async def test_first_startup_preserves_host_order(tmp_path: Path) -> None:
    source = (
        "import marimo\napp = marimo.App()\n"
        "@app.cell\ndef _():\n    x = 1\n    return (x,)\n"
        "@app.cell\ndef _():\n    y = 2\n    return (y,)\n"
    )
    async with open_host(tmp_path, source) as (app, notebook_id, events):
        notebook = await app.state.host_context.bridge.host.notebook(
            notebook_id
        )
        session = next(iter(app.state.session_manager.sessions.values()))
        startup = CreateNotebookCommand(
            execution_requests=tuple(
                ExecuteCellCommand(cell_id=cell.id, code=cell.code)
                for cell in notebook.document
            ),
            cell_ids=tuple(cell.id for cell in notebook.document),
            set_ui_element_value_request=UpdateUIElementCommand(
                object_ids=[], values=[]
            ),
            auto_run=False,
        )
        order = list(reversed(startup.cell_ids))
        edited = await finished(
            app,
            "POST",
            f"/notebooks/{notebook_id}/edits",
            headers=key("reorder-before-startup"),
            body=json.dumps(
                {
                    "changes": [
                        {"kind": "set_order", "base_etag": "*", "order": order}
                    ]
                }
            ).encode(),
        )
        assert edited.status == 200, edited.body
        revision = notebook.document.etag

        session.put_control_request(startup, from_consumer_id=None)
        accepted = await finished(
            app,
            "POST",
            f"/notebooks/{notebook_id}/runtime/execute",
            headers=key("after-startup"),
            body=b'{"code":"6 * 7"}',
        )
        assert accepted.status == 202, accepted.body
        await wait_for(
            events,
            lambda response: any(
                r.get("data", {}).get("run", {}).get("id")
                == accepted.json()["id"]
                and r["data"]["run"]["state"]["status"] == "completed"
                for r in response.records
            ),
        )
        assert (notebook.document.etag, [c.id for c in notebook.document]) == (
            revision,
            order,
        )


@pytest.mark.parametrize("scratch", [False, True])
async def test_repeated_startup_preserves_host_edits(
    tmp_path: Path, scratch: bool
) -> None:
    source = (
        "import marimo\napp = marimo.App()\n"
        "@app.cell\ndef _():\n    import marimo as mo\n    return (mo,)\n"
        '@app.cell\ndef _(mo):\n    mo.md("Ready")\n    return\n'
    )
    async with open_host(tmp_path, source) as (app, notebook_id, events):
        notebook = await app.state.host_context.bridge.host.notebook(
            notebook_id
        )
        session = next(iter(app.state.session_manager.sessions.values()))
        imports, markdown = notebook.document
        startup = CreateNotebookCommand(
            execution_requests=tuple(
                ExecuteCellCommand(cell_id=cell.id, code=cell.code)
                for cell in notebook.document
            ),
            cell_ids=tuple(cell.id for cell in notebook.document),
            set_ui_element_value_request=UpdateUIElementCommand(
                object_ids=[], values=[]
            ),
            auto_run=False,
        )
        session.put_control_request(startup, from_consumer_id=None)
        await wait_for(
            events,
            lambda response: any(
                r.get("data", {}).get("execution", {}).get("cell_id")
                == markdown.id
                and r["data"]["execution"]["state"]["status"] == "completed"
                for r in response.records
            ),
        )
        original_result = notebook.executions.current(markdown.id)
        assert original_result is not None
        order = ["answer", "definition", markdown.id, imports.id]
        edited = await finished(
            app,
            "POST",
            f"/notebooks/{notebook_id}/edits",
            headers=key("edit-before-startup-retry"),
            body=json.dumps(
                {
                    "changes": [
                        {
                            "kind": "create_cell",
                            "cell": {"id": "definition", "code": "x = 40"},
                        },
                        {
                            "kind": "create_cell",
                            "cell": {"id": "answer", "code": "x + 2"},
                        },
                        {
                            "kind": "replace_cell",
                            "base_etag": markdown.etag,
                            "cell": {
                                "id": markdown.id,
                                "code": 'mo.md("Edited")',
                            },
                        },
                        {
                            "kind": "set_order",
                            "base_etag": "*",
                            "order": order,
                        },
                    ]
                }
            ).encode(),
        )
        assert edited.status == 200, edited.body
        revision = notebook.document.etag

        # A startup request captured before the edit reaches the kernel late.
        session.put_control_request(startup, from_consumer_id=None)
        accepted = await finished(
            app,
            "POST",
            f"/notebooks/{notebook_id}/runtime/"
            + ("execute" if scratch else "runs"),
            headers=key("run-after-edit"),
            body=json.dumps(
                {"code": "6 * 7"} if scratch else {"cells": [{"id": "answer"}]}
            ).encode(),
        )
        assert accepted.status == 202, accepted.body
        run_id = accepted.json()["id"]
        await wait_for(
            events,
            lambda response: any(
                r.get("data", {}).get("run", {}).get("id") == run_id
                and r["data"]["run"]["state"]["status"] == "completed"
                for r in response.records
            ),
        )
        [completed] = [
            r["data"]["run"]
            for r in events.records
            if r.get("data", {}).get("run", {}).get("id") == run_id
            and r["data"]["run"]["state"]["status"] == "completed"
        ]
        assert completed["state"]["outcome"]["kind"] == "succeeded"
        assert (notebook.document.etag, [c.id for c in notebook.document]) == (
            revision,
            order,
        )
        assert notebook.executions.current(markdown.id) == original_result


@pytest.mark.parametrize(
    "notebook_source",
    [
        (
            "import marimo\napp = marimo.App()\n"
            "@app.cell\ndef _():\n    import marimo as mo\n    return (mo,)\n"
            '@app.cell\ndef _(mo):\n    mo.md("# Startup markdown")\n    return\n'
            "@app.cell\ndef _():\n    answer = 42\n    return (answer,)\n"
        )
    ],
    indirect=True,
    ids=["markdown"],
)
@pytest.mark.parametrize("run_cell", [False, True])
async def test_startup_markdown_has_a_retained_result_and_its_own_completed_run(
    live_host: tuple[Starlette, str, Response], run_cell: bool
) -> None:
    app, notebook_id, events = live_host
    notebook = await app.state.host_context.bridge.host.notebook(notebook_id)
    _, markdown, regular = notebook.document
    requested_run = None
    if run_cell:
        accepted = await finished(
            app,
            "POST",
            f"/notebooks/{notebook_id}/runtime/runs",
            headers=key("after-markdown"),
            body=json.dumps(
                {"cells": [{"id": regular.id, "etag": regular.etag}]}
            ).encode(),
        )
        assert accepted.status == 202
        requested_run = accepted.json()["id"]
    else:
        session = next(iter(app.state.session_manager.sessions.values()))
        session.instantiate(
            InstantiateNotebookRequest(
                object_ids=[], values=[], auto_run=False
            ),
            http_request=None,
        )
    await wait_for(
        events,
        lambda response: (
            len(
                {
                    r["data"]["run"]["id"]
                    for r in response.records
                    if r.get("data", {})
                    .get("run", {})
                    .get("state", {})
                    .get("status")
                    == "completed"
                }
            )
            == (2 if run_cell else 1)
        ),
    )
    completed = {
        r["data"]["run"]["id"]: r["data"]["run"]["state"]["outcome"]["kind"]
        for r in events.records
        if r.get("data", {}).get("run", {}).get("state", {}).get("status")
        == "completed"
    }
    result = notebook.executions.current(markdown.id)
    assert result is not None
    execution = result.execution
    assert execution.run_id is not None
    assert (type(execution.state), execution.code_fingerprint) == (
        protocol.ExecutionCompleted,
        markdown.code_fingerprint,
    )
    assert execution.state.outcome == protocol.SucceededOutcome()
    assert result.output is not None
    assert result.output.media is not None
    assert result.output.media.mimetype == "text/markdown"
    assert "Startup markdown" in result.output.media.data
    expected = {execution.run_id: "succeeded"}
    regular_result = notebook.executions.current(regular.id)
    if requested_run is not None:
        assert requested_run != execution.run_id
        expected[requested_run] = "succeeded"
        assert regular_result is not None
        assert (
            regular_result.execution.run_id,
            type(regular_result.execution.state),
        ) == (requested_run, protocol.ExecutionCompleted)
    else:
        assert regular_result is None
    assert completed == expected


async def test_thread_updates_a_completed_cells_display_and_snapshot(
    tmp_path: Path,
) -> None:
    gate = tmp_path / "release-thread"
    source = f"""import marimo
app = marimo.App()

@app.cell
def _():
    import marimo as mo
    def _work():
        import time
        from pathlib import Path
        while not Path({str(gate)!r}).exists():
            time.sleep(0.01)
        mo.output.replace(mo.Html("<b>late</b>"))
    mo.Thread(target=_work, daemon=True).start()
    mo.Html("<b>initial</b>")
    return (mo,)
"""
    async with open_host(tmp_path, source) as (app, notebook_id, events):
        notebook = await app.state.host_context.bridge.host.notebook(
            notebook_id
        )
        [cell] = notebook.document
        accepted = await finished(
            app,
            "POST",
            f"/notebooks/{notebook_id}/runtime/runs",
            headers=key("thread"),
            body=json.dumps({"cells": [{"id": cell.id}]}).encode(),
        )
        assert accepted.status == 202
        run_id = accepted.json()["id"]
        await wait_for(events, lambda s: run_outcome(s, run_id) == "succeeded")
        before = notebook.executions.current(cell.id)
        assert before is not None
        run = notebook.executions.run(protocol.RunId(run_id))
        gate.touch()
        await wait_for(
            events,
            lambda s: any(
                r.get("event") == "output"
                and r["data"]["output"]["media"]
                == {"mimetype": "text/html", "data": "<b>late</b>"}
                for r in s.records
            ),
        )
        assert before.output is not None
        expected = replace(
            before.output,
            media=protocol.Media(mimetype="text/html", data="<b>late</b>"),
        )
        assert notebook.executions.current(cell.id) == dataclasses.replace(
            before, output=expected
        )
        assert notebook.executions.run(protocol.RunId(run_id)) == run
        snapshot = app.state.host_context.bridge.host.events(
            notebook_id=notebook_id
        )
        assert [
            event.event.data.output
            for event in snapshot
            if isinstance(event.event, protocol.OutputEvent)
        ] == [expected]


@pytest.fixture
async def gated_host(
    tmp_path: Path,
) -> AsyncIterator[tuple[Starlette, str, Response, Path]]:
    """A notebook whose first cell runs until the test creates `gate`."""
    gate = tmp_path / "gate"
    source = (
        "import marimo\napp = marimo.App()\n"
        "@app.cell\ndef _():\n"
        "    import pathlib, time\n"
        "    for _ in range(1000):\n"
        f"        if pathlib.Path({str(gate)!r}).exists():\n"
        "            break\n"
        "        time.sleep(0.01)\n"
        "    slow = 1\n    return (slow,)\n"
        "@app.cell\ndef _():\n    quick = 2\n    return (quick,)\n"
    )
    async with open_host(tmp_path, source) as (app, notebook_id, events):
        yield app, notebook_id, events, gate


def run_transitions(stream: Response, *run_ids: str) -> list[tuple[str, str]]:
    return [
        (r["data"]["run"]["id"], r["data"]["run"]["state"]["status"])
        for r in stream.records
        if r.get("data", {}).get("run", {}).get("id") in run_ids
    ]


def run_outcome(stream: Response, run_id: str) -> str | None:
    return next(
        (
            r["data"]["run"]["state"]["outcome"]["kind"]
            for r in reversed(stream.records)
            if r.get("data", {}).get("run", {}).get("id") == run_id
            and r["data"]["run"]["state"]["status"] == "completed"
        ),
        None,
    )


def cell_target(cell: object) -> bytes:
    return json.dumps(
        {"cells": [{"id": cell.id, "etag": cell.etag}]}  # type: ignore[attr-defined]
    ).encode()


@pytest.mark.parametrize(
    "notebook_source",
    [
        (
            "import marimo\napp = marimo.App()\n@app.cell\ndef _():\n"
            "    x = int(input('Value? '))\n    x\n    return (x,)\n"
        )
    ],
    indirect=True,
)
async def test_rerun_retains_the_display_for_a_new_client(
    live_host: tuple[Starlette, str, Response],
) -> None:
    app, notebook_id, live = live_host
    notebook = await app.state.host_context.bridge.host.notebook(notebook_id)
    [cell] = notebook.document
    session_id = next(iter(app.state.session_manager.sessions))
    base = f"/notebooks/{notebook_id}/runtime"

    async def run_until_prompt(label: str) -> tuple[str, dict[str, Any]]:
        start = len(live.records)
        run = await finished(
            app,
            "POST",
            f"{base}/runs",
            headers={**key(label), "Marimo-Session-Id": session_id},
            body=cell_target(cell),
        )
        assert run.status == 202, run.body
        await wait_for(
            live,
            lambda r: any(
                e.get("event") == "input" for e in r.records[start:]
            ),
        )
        return run.json()["id"], next(
            e["data"]["input"]
            for e in live.records[start:]
            if e.get("event") == "input"
        )

    async def answer(run_id: str, prompt: dict[str, Any], value: str) -> None:
        reply = await finished(
            app,
            "POST",
            f"{base}/inputs/{prompt['id']}/reply",
            headers=key(f"answer-{value}"),
            body=json.dumps({"value": value}).encode(),
        )
        assert reply.status == 200, reply.body
        await wait_for(live, lambda r: run_outcome(r, run_id) is not None)
        assert run_outcome(live, run_id) == "succeeded"

    first, old_prompt = await run_until_prompt("first")
    await answer(first, old_prompt, "42")
    old = old_prompt["execution_id"]
    old_output = shown(live, old)
    assert old_output is not None
    assert "42" in old_output["data"]

    second, prompt = await run_until_prompt("second")
    new = prompt["execution_id"]
    fresh, task, disconnect = request(
        app, "GET", f"/notebooks/{notebook_id}/events", headers=AUTH
    )
    try:
        await wait_for(fresh, lambda r: "ready" in r.names())
        state = Snapshot.decode(fresh.records)
        assert state == Snapshot.decode(live.records)
        assert state.variables == {}
        assert set(state.executions) == {old, new}
        assert shown(fresh, old) == old_output
        assert shown(fresh, new) is None
        assert prompt["status"] == "pending"
        assert prompt in [
            e["data"]["input"]
            for e in fresh.records
            if e.get("event") == "input"
        ]

        await answer(second, prompt, "43")
        await wait_for(fresh, lambda r: run_outcome(r, second) is not None)
        state = Snapshot.decode(fresh.records)
        assert state == Snapshot.decode(live.records)
        assert list(state.executions) == [new]
        assert [v.name for v in state.variables.values()] == ["x"]
        assert shown(fresh, new) == shown(live, new)
        assert "43" in shown(fresh, new)["data"]
    finally:
        disconnect()
        await task


async def test_runs_accepted_while_busy_start_in_order(
    gated_host: tuple[Starlette, str, Response, Path],
) -> None:
    app, notebook_id, events, gate = gated_host
    notebook = await app.state.host_context.bridge.host.notebook(notebook_id)
    slow, quick = notebook.document
    runs = f"/notebooks/{notebook_id}/runtime/runs"

    first = await finished(
        app, "POST", runs, headers=key("first"), body=cell_target(slow)
    )
    assert first.status == 202, first.body
    first_id = first.json()["id"]
    await wait_for(
        events, lambda s: (first_id, "running") in run_transitions(s, first_id)
    )

    second = await finished(
        app, "POST", runs, headers=key("second"), body=cell_target(quick)
    )
    assert second.status == 202, second.body
    second_id = second.json()["id"]
    assert second.json()["state"] == {"status": "queued"}
    await wait_for(
        events,
        lambda s: (second_id, "queued") in run_transitions(s, second_id),
    )
    assert run_outcome(events, first_id) is None

    gate.touch()
    await wait_for(events, lambda s: run_outcome(s, second_id) is not None)
    seen = run_transitions(events, first_id, second_id)
    assert seen.index((first_id, "completed")) < seen.index(
        (second_id, "running")
    )
    assert run_outcome(events, first_id) == "succeeded"
    assert run_outcome(events, second_id) == "succeeded"


async def test_interrupting_a_queued_run_cancels_it_before_it_starts(
    gated_host: tuple[Starlette, str, Response, Path],
) -> None:
    app, notebook_id, events, gate = gated_host
    notebook = await app.state.host_context.bridge.host.notebook(notebook_id)
    slow, quick = notebook.document
    runs = f"/notebooks/{notebook_id}/runtime/runs"
    execute = f"/notebooks/{notebook_id}/runtime/execute"

    first = await finished(
        app, "POST", runs, headers=key("first"), body=cell_target(slow)
    )
    assert first.status == 202, first.body
    first_id = first.json()["id"]
    await wait_for(
        events, lambda s: (first_id, "running") in run_transitions(s, first_id)
    )
    queued = await finished(
        app, "POST", runs, headers=key("queued"), body=cell_target(quick)
    )
    assert queued.status == 202, queued.body
    queued_id = queued.json()["id"]
    await wait_for(
        events,
        lambda s: (queued_id, "queued") in run_transitions(s, queued_id),
    )

    cancelled = await finished(
        app, "DELETE", f"{runs}/{queued_id}", headers=key("cancel")
    )
    assert cancelled.status == 202, cancelled.body
    assert run_outcome(events, first_id) is None

    # The kernel reaches the cancellation once the first run lets it go.
    gate.touch()
    await wait_for(events, lambda s: run_outcome(s, queued_id) is not None)
    assert run_outcome(events, first_id) == "succeeded"
    assert run_outcome(events, queued_id) == "cancelled"
    assert not any(
        r.get("data", {}).get("execution", {}).get("run_id") == queued_id
        for r in events.records
    )

    checked = await finished(
        app,
        "POST",
        execute,
        headers=key("check"),
        body=json.dumps({"code": "assert 'quick' not in globals()"}).encode(),
    )
    assert checked.status == 202
    await wait_for(
        events, lambda s: run_outcome(s, checked.json()["id"]) is not None
    )
    assert run_outcome(events, checked.json()["id"]) == "succeeded"


@pytest.mark.parametrize(
    "notebook_source",
    [
        (
            "import marimo\napp = marimo.App()\n"
            "@app.cell\ndef _():\n    answer = input('prompt')\n    return (answer,)\n"
        )
    ],
    indirect=True,
)
async def test_host_cell_input_fails_without_waiting_for_stdin(
    live_host: tuple[Starlette, str, Response],
) -> None:
    app, notebook_id, events = live_host
    notebook = await app.state.host_context.bridge.host.notebook(notebook_id)
    cell = next(iter(notebook.document))
    accepted = await finished(
        app,
        "POST",
        f"/notebooks/{notebook_id}/runtime/runs",
        headers=key("run"),
        body=json.dumps({"cells": [{"id": cell.id}]}).encode(),
    )
    assert accepted.status == 202, accepted.body
    await wait_for(
        events,
        lambda stream: any(
            r.get("data", {}).get("run", {}).get("id") == accepted.json()["id"]
            and r["data"]["run"]["state"]["status"] == "completed"
            for r in stream.records
        ),
    )
    [execution] = [
        r["data"]["execution"]
        for r in events.records
        if r.get("data", {})
        .get("execution", {})
        .get("state", {})
        .get("status")
        == "completed"
    ]
    assert execution["state"]["outcome"]["error"]["name"] == "EOFError"
    assert notebook.executions.active() is None


async def test_background_output_after_a_scratch_run_is_dropped(
    live_host: tuple[Starlette, str, Response],
) -> None:
    """A completed scratch run is history; the backend forgets it.

    Output its code produces later, from a background thread, has no
    current execution to join and never reaches clients.
    """
    app, notebook_id, events = live_host
    execute = f"/notebooks/{notebook_id}/runtime/execute"
    code = """import builtins
import threading
import marimo as mo
builtins._host_test_gate = threading.Event()
builtins._host_test_printed = threading.Event()
def worker():
    builtins._host_test_gate.wait(5)
    print("late output")
    builtins._host_test_printed.set()
mo.Thread(target=worker).start()
"""
    first = await finished(
        app,
        "POST",
        execute,
        headers=key("first"),
        body=json.dumps({"code": code}).encode(),
    )
    assert first.status == 202
    await wait_for(
        events,
        lambda response: any(
            r.get("data", {}).get("run", {}).get("id") == first.json()["id"]
            and r["data"]["run"]["state"]["status"] == "completed"
            for r in response.records
        ),
    )
    second = await finished(
        app,
        "POST",
        execute,
        headers=key("second"),
        body=json.dumps(
            {
                "code": "import builtins\nbuiltins._host_test_gate.set()\nassert builtins._host_test_printed.wait(5)\ndel builtins._host_test_gate, builtins._host_test_printed"
            }
        ).encode(),
    )
    assert second.status == 202
    await wait_for(
        events,
        lambda response: any(
            r.get("data", {}).get("run", {}).get("id") == second.json()["id"]
            and r["data"]["run"]["state"]["status"] == "completed"
            for r in response.records
        ),
    )
    assert (
        next(
            r["data"]["run"]["state"]["outcome"]["kind"]
            for r in reversed(events.records)
            if r.get("data", {}).get("run", {}).get("id")
            == second.json()["id"]
        )
        == "succeeded"
    )
    console = [
        r["data"]["console"]
        for r in events.records
        if r.get("event") == "console"
    ]
    assert not any(
        "late output" in item["content"]["text"] for item in console
    )


async def test_queued_cancellation_never_executes_the_code(
    live_host: tuple[Starlette, str, Response], tmp_path: Path
) -> None:
    app, notebook_id, events = live_host
    session = next(iter(app.state.session_manager.sessions.values()))
    marker = tmp_path / "executed"
    runs = f"/notebooks/{notebook_id}/runtime/runs"
    execute = f"/notebooks/{notebook_id}/runtime/execute"
    async with session.scratchpad_lock:
        accepted = await finished(
            app,
            "POST",
            execute,
            headers=key("canceled"),
            body=json.dumps(
                {
                    "code": f"__import__('pathlib').Path({str(marker)!r}).touch()"
                }
            ).encode(),
        )
        assert accepted.status == 202
        interrupted = await finished(
            app,
            "DELETE",
            runs + "/" + accepted.json()["id"],
            headers=key("interrupt"),
        )
        assert interrupted.status == 202
        await wait_for(
            events,
            lambda response: any(
                r.get("data", {}).get("run", {}).get("state", {}).get("status")
                == "completed"
                for r in response.records
            ),
        )
    assert run_outcome(events, accepted.json()["id"]) == "cancelled"
    assert not any(
        r.get("data", {}).get("execution", {}).get("run_id")
        == accepted.json()["id"]
        for r in events.records
    )
    following = await finished(
        app, "POST", execute, headers=key("next"), body=b'{"code":"42"}'
    )
    assert following.status == 202
    await wait_for(
        events,
        lambda response: any(
            r.get("data", {}).get("run", {}).get("id")
            == following.json()["id"]
            and r["data"]["run"]["state"]["status"] == "completed"
            for r in response.records
        ),
    )
    assert not marker.exists()


async def test_run_retries_return_the_result_even_after_restart(
    live_host: tuple[Starlette, str, Response], tmp_path: Path
) -> None:
    app, notebook_id, events = live_host
    runtime = f"/notebooks/{notebook_id}/runtime"
    runs = runtime + "/execute"
    marker = tmp_path / "executions"
    body = json.dumps(
        {
            "code": (
                f"_marker = __import__('pathlib').Path({str(marker)!r})\n"
                "_marker.write_text((_marker.read_text() if _marker.exists() else '') + 'x')"
            )
        }
    ).encode()
    accepted = await finished(
        app, "POST", runs, headers=key("once"), body=body
    )
    assert accepted.status == 202
    await wait_for(
        events,
        lambda response: any(
            r.get("data", {}).get("run", {}).get("state", {}).get("status")
            == "completed"
            for r in response.records
        ),
    )
    [completed] = [
        r["data"]["run"]
        for r in events.records
        if r.get("data", {}).get("run", {}).get("state", {}).get("status")
        == "completed"
    ]
    replayed = await finished(
        app, "POST", runs, headers=key("once"), body=body
    )
    assert replayed.status == 202
    assert replayed.json() == completed

    restarted = await finished(
        app, "POST", runtime + "/restart", headers=key("restart")
    )
    assert restarted.status == 202
    new_runtime_id = restarted.json()["id"]
    assert restarted.json()["state"]["status"] == "starting"
    await wait_for(
        events,
        lambda response: any(
            r.get("event") == "runtime"
            and r["data"]["runtime"]["id"] == new_runtime_id
            and r["data"]["runtime"]["state"]["status"] == "ready"
            for r in response.records
        ),
        timeout=15,
    )
    replayed = await finished(
        app, "POST", runs, headers=key("once"), body=body
    )
    assert replayed.status == 202
    assert replayed.json() == completed
    assert marker.read_text() == "x"


CASCADE_NOTEBOOK = """import marimo
app = marimo.App()

@app.cell
def _():
    import anywidget
    import traitlets
    import threading
    import marimo as mo
    class CounterWidget(anywidget.AnyWidget):
        value = traitlets.Int(0).tag(sync=True)
    counter = CounterWidget()
    get_x, set_x = mo.state(counter.value)
    counter.observe(lambda _: set_x(counter.value), names="value")
    gate = threading.Event()
    return counter, get_x, set_x, gate, mo

@app.cell
def _(mo):
    get_y, set_y = mo.state(0)
    return get_y, set_y

@app.cell
def _(get_x, set_y):
    current = get_x()
    if current == 99:
        raise ValueError("downstream failed")
    set_y(current)
    return

@app.cell
def _(get_y):
    print(10 + get_y())
    return
"""


async def initialize_cascade(app: Starlette, events: Response) -> None:
    # Pytest can import the test directory as an empty namespace package.
    if not hasattr(pytest.importorskip("anywidget"), "AnyWidget"):
        pytest.skip("requires anywidget")
    session = next(iter(app.state.session_manager.sessions.values()))
    session.instantiate(
        InstantiateNotebookRequest(object_ids=[], values=[], auto_run=True),
        http_request=None,
    )
    await wait_for(
        events,
        lambda response: any(
            r.get("data", {}).get("run", {}).get("state", {}).get("status")
            == "completed"
            for r in response.records
        ),
        # Initial widget imports and construction can be slow on CI.
        timeout=15,
    )
    runs = [
        r["data"]["run"] for r in events.records if r.get("event") == "run"
    ]
    assert runs[-1]["state"]["outcome"]["kind"] == "succeeded", [
        r["data"]["execution"]["state"]["outcome"]
        for r in events.records
        if r.get("event") == "execution"
        and r["data"]["execution"]["state"]["status"] == "completed"
    ]


@pytest.mark.requires("anywidget", "traitlets")
@pytest.mark.parametrize(
    "notebook_source", [CASCADE_NOTEBOOK], indirect=True, ids=["widget"]
)
@pytest.mark.parametrize(
    ("value", "outcome", "children"), [(20, "succeeded", 2), (99, "failed", 1)]
)
async def test_scratch_run_includes_the_full_reactive_cycle(
    live_host: tuple[Starlette, str, Response],
    value: int,
    outcome: str,
    children: int,
) -> None:
    app, notebook_id, events = live_host
    await initialize_cascade(app, events)
    accepted = await finished(
        app,
        "POST",
        f"/notebooks/{notebook_id}/runtime/execute",
        headers=key("cascade"),
        body=json.dumps({"code": f"counter.value = {value}"}).encode(),
    )
    assert accepted.status == 202
    await wait_for(
        events,
        lambda response: any(
            r.get("data", {}).get("run", {}).get("id") == accepted.json()["id"]
            and r["data"]["run"]["state"]["status"] == "completed"
            for r in response.records
        ),
    )
    records = [
        r
        for r in events.records
        if r.get("data", {}).get("request_id") == "cascade"
    ]
    assert records[-1]["event"] == "run"
    assert records[-1]["data"]["run"]["state"]["outcome"]["kind"] == outcome
    executions = [
        r["data"]["execution"]
        for r in records
        if r["event"] == "execution"
        and r["data"]["execution"]["state"]["status"] == "completed"
    ]
    assert len(executions) == children + 1
    root, *downstream = executions
    assert root["cell_id"] is None
    assert root["state"]["outcome"]["kind"] == "succeeded"
    assert all(
        e["run_id"] == accepted.json()["id"]
        and e["cell_id"] is not None
        and e["caused_by_id"] == root["id"]
        for e in downstream
    )
    assert downstream[-1]["state"]["outcome"]["kind"] == (
        "failed" if outcome == "failed" else "succeeded"
    )
    if outcome == "succeeded":
        consoles = [
            r["data"]["console"] for r in records if r["event"] == "console"
        ]
        assert "".join(c["content"]["text"] for c in consoles) == "30\n"
        assert {c["execution_id"] for c in consoles} == {downstream[-1]["id"]}


@pytest.mark.requires("anywidget", "traitlets")
@pytest.mark.parametrize(
    "notebook_source", [CASCADE_NOTEBOOK], indirect=True, ids=["widget"]
)
@pytest.mark.parametrize("command", [False, True])
async def test_detached_reactivity_starts_a_new_run(
    live_host: tuple[Starlette, str, Response],
    command: bool,
) -> None:
    app, notebook_id, events = live_host
    await initialize_cascade(app, events)
    origin = (
        "import asyncio\n"
        "import marimo._code_mode as cm\n"
        "from marimo._runtime.commands import ExecuteCellCommand, ExecuteCellsCommand\n"
        "ctx = cm.get_context()\n"
        "async def later():\n"
        "    await asyncio.to_thread(gate.wait)\n"
        "    await ctx.execute_command(ExecuteCellsCommand(execution_requests=[ExecuteCellCommand(cell_id='later', code='print(30)')]))\n"
        "asyncio.create_task(later())"
        if command
        else "mo.Thread(target=lambda: (gate.wait(), set_x(20))).start()"
    )
    submitted = {}
    for request_id, code in [
        ("origin", origin),
        ("release", "gate.set()"),
    ]:
        accepted = await finished(
            app,
            "POST",
            f"/notebooks/{notebook_id}/runtime/execute",
            headers=key(request_id),
            body=json.dumps({"code": code}).encode(),
        )
        assert accepted.status == 202
        run_id = accepted.json()["id"]
        submitted[request_id] = run_id
        await wait_for(
            events,
            lambda response, run_id=run_id: any(
                r.get("data", {}).get("run", {}).get("id") == run_id
                and r["data"]["run"]["state"]["status"] == "completed"
                for r in response.records
            ),
        )
    await wait_for(
        events,
        lambda response: any(
            "30\n"
            in r.get("data", {})
            .get("console", {})
            .get("content", {})
            .get("text", "")
            for r in response.records
        ),
    )
    printed = next(
        r["data"]["console"]
        for r in events.records
        if "30\n"
        in r.get("data", {})
        .get("console", {})
        .get("content", {})
        .get("text", "")
    )
    execution = next(
        r["data"]["execution"]
        for r in events.records
        if r.get("data", {}).get("execution", {}).get("id")
        == printed["execution_id"]
    )
    assert execution["run_id"] not in submitted.values()
    await wait_for(
        events,
        lambda response: any(
            r.get("data", {}).get("run", {}).get("id") == execution["run_id"]
            and r["data"]["run"]["state"]["status"] == "completed"
            for r in response.records
        ),
    )
    origin = [
        r["data"]["run"]
        for r in events.records
        if r.get("data", {}).get("run", {}).get("id") == submitted["origin"]
    ]
    assert [r["state"]["status"] for r in origin] == [
        "queued",
        "running",
        "completed",
    ]
    assert origin[-1]["state"]["outcome"]["kind"] == "succeeded"


async def test_nested_evaluations_keep_the_scratch_result_and_skipped_child(
    live_host: tuple[Starlette, str, Response],
) -> None:
    app, notebook_id, events = live_host
    code = (
        "import marimo._code_mode as cm\n"
        "async with cm.get_context() as ctx:\n"
        "    a = ctx.create_cell('x = 1/0')\n"
        "    b = ctx.create_cell('y = x + 1')\n"
        "    ctx.run_cell(a)\n"
        "    ctx.run_cell(b)\n"
        "42"
    )
    accepted = await finished(
        app,
        "POST",
        f"/notebooks/{notebook_id}/runtime/execute",
        headers=key("nested"),
        body=json.dumps({"code": code}).encode(),
    )
    assert accepted.status == 202
    await wait_for(
        events,
        lambda response: any(
            r.get("data", {}).get("run", {}).get("id") == accepted.json()["id"]
            and r["data"]["run"]["state"]["status"] == "completed"
            for r in response.records
        ),
    )
    records = [
        r
        for r in events.records
        if r.get("data", {}).get("request_id") == "nested"
    ]
    assert records[-1]["data"]["run"]["state"]["outcome"]["kind"] == "failed"
    executions = [
        r["data"]["execution"]
        for r in records
        if r["event"] == "execution"
        and r["data"]["execution"]["state"]["status"] == "completed"
    ]
    assert len(executions) == 3
    [root] = [e for e in executions if e["cell_id"] is None]
    assert root["state"]["outcome"]["kind"] == "succeeded"
    assert "42" in shown(events, root["id"])["data"]
    children = [e for e in executions if e["cell_id"] is not None]
    assert all(e["caused_by_id"] == root["id"] for e in children)
    assert {
        e["code_fingerprint"]: e["state"]["outcome"]["kind"] for e in children
    } == {
        code_fingerprint("x = 1/0"): "failed",
        code_fingerprint("y = x + 1"): "skipped",
    }


async def test_a_fixed_cell_replaces_its_failed_compilation(
    live_host: tuple[Starlette, str, Response],
) -> None:
    app, notebook_id, events = live_host
    code = (
        "import marimo._code_mode as cm\n"
        "from marimo._runtime.commands import ExecuteCellCommand, ExecuteCellsCommand\n"
        "await cm.get_context().execute_command(ExecuteCellsCommand(execution_requests=[ExecuteCellCommand(cell_id='child', code='if !!!')]))\n"
        "await cm.get_context().execute_command(ExecuteCellsCommand(execution_requests=[ExecuteCellCommand(cell_id='child', code='x = 42')]))\n"
        "42"
    )
    accepted = await finished(
        app,
        "POST",
        f"/notebooks/{notebook_id}/runtime/execute",
        headers=key("retry"),
        body=json.dumps({"code": code}).encode(),
    )
    assert accepted.status == 202
    await wait_for(
        events,
        lambda response: any(
            r.get("data", {}).get("run", {}).get("id") == accepted.json()["id"]
            and r["data"]["run"]["state"]["status"] == "completed"
            for r in response.records
        ),
    )
    executions = [
        r["data"]["execution"]
        for r in events.records
        if r.get("data", {}).get("execution", {}).get("cell_id") == "child"
        and r["data"]["execution"]["state"]["status"] == "completed"
    ]
    assert [
        (e["code_fingerprint"], e["state"]["outcome"]["kind"])
        for e in executions
    ] == [
        (code_fingerprint("if !!!"), "failed"),
        (code_fingerprint("x = 42"), "succeeded"),
    ]
    assert len({e["id"] for e in executions}) == 2
    runs = [
        r["data"]["run"]
        for r in events.records
        if r.get("data", {}).get("run", {}).get("id") == accepted.json()["id"]
    ]
    assert runs[-1]["state"]["outcome"]["kind"] == "failed"


async def test_nested_commands_can_run_a_cell_queued_by_the_outer_command(
    live_host: tuple[Starlette, str, Response],
) -> None:
    app, notebook_id, events = live_host
    inner = (
        "x = 42\n"
        "import marimo._code_mode as cm\n"
        "from marimo._runtime.commands import ExecuteCellCommand, ExecuteCellsCommand\n"
        "await cm.get_context().execute_command(ExecuteCellsCommand("
        "execution_requests=[ExecuteCellCommand(cell_id='b', code='print(x)')]))"
    )
    code = (
        "import marimo._code_mode as cm\n"
        "from marimo._runtime.commands import ExecuteCellCommand, ExecuteCellsCommand\n"
        "await cm.get_context().execute_command(ExecuteCellsCommand("
        f"execution_requests=[ExecuteCellCommand(cell_id='a', code={inner!r}), ExecuteCellCommand(cell_id='b', code='print(x)')]))"
    )
    accepted = await finished(
        app,
        "POST",
        f"/notebooks/{notebook_id}/runtime/execute",
        headers=key("nested-queue"),
        body=json.dumps({"code": code}).encode(),
    )
    assert accepted.status == 202
    await wait_for(
        events,
        lambda response: any(
            r.get("data", {}).get("run", {}).get("id") == accepted.json()["id"]
            and r["data"]["run"]["state"]["status"] == "completed"
            for r in response.records
        ),
    )
    executions = [
        r["data"]["execution"]
        for r in events.records
        if r.get("data", {}).get("execution", {}).get("cell_id") == "b"
        and r["data"]["execution"]["state"]["status"] == "completed"
    ]
    assert [e["state"]["outcome"]["kind"] for e in executions] == [
        "succeeded",
        "succeeded",
    ]
    assert len({e["id"] for e in executions}) == 2
    runs = [
        r["data"]["run"]
        for r in events.records
        if r.get("data", {}).get("run", {}).get("id") == accepted.json()["id"]
    ]
    assert runs[-1]["state"]["outcome"]["kind"] == "succeeded"


@pytest.mark.parametrize("nested_scratch", [False, True])
@pytest.mark.parametrize("child_code", ["1/0", "if !!!"])
async def test_awaited_commands_join_the_enclosing_run(
    live_host: tuple[Starlette, str, Response],
    nested_scratch: bool,
    child_code: str,
) -> None:
    app, notebook_id, events = live_host
    command = (
        f"ExecuteScratchpadCommand(code={child_code!r}, request=None)"
        if nested_scratch
        else f"ExecuteCellsCommand(execution_requests=[ExecuteCellCommand(cell_id='child', code={child_code!r})])"
    )
    sibling = (
        "await cm.get_context().execute_command(ExecuteScratchpadCommand(code='3 * 3', request=None))\n"
        if nested_scratch
        else ""
    )
    code = (
        "import marimo._code_mode as cm\n"
        "from marimo._runtime.commands import ExecuteCellCommand, ExecuteCellsCommand, ExecuteScratchpadCommand\n"
        f"await cm.get_context().execute_command({command})\n{sibling}42"
    )
    before = len(events.records)
    accepted = await finished(
        app,
        "POST",
        f"/notebooks/{notebook_id}/runtime/execute",
        headers=key("awaited"),
        body=json.dumps({"code": code}).encode(),
    )
    assert accepted.status == 202
    await wait_for(
        events,
        lambda response: any(
            r.get("data", {}).get("run", {}).get("id") == accepted.json()["id"]
            and r["data"]["run"]["state"]["status"] == "completed"
            for r in response.records
        ),
    )
    records = events.records[before:]
    runs = [r["data"]["run"] for r in records if r.get("event") == "run"]
    assert {r["id"] for r in runs} == {accepted.json()["id"]}
    assert runs[-1]["state"]["outcome"]["kind"] == "failed"
    executions = [
        r["data"]["execution"]
        for r in records
        if r.get("event") == "execution"
        and r["data"]["execution"]["state"]["status"] == "completed"
    ]
    assert len(executions) == (3 if nested_scratch else 2)
    [root] = [e for e in executions if e["caused_by_id"] is None]
    children = [e for e in executions if e["caused_by_id"] == root["id"]]
    assert len(children) == len(executions) - 1
    child = children[0]
    assert root["state"]["outcome"]["kind"] == "succeeded"
    assert "42" in shown(events, root["id"])["data"]
    assert child["state"]["outcome"]["kind"] == "failed"
    assert child["code_fingerprint"] == code_fingerprint(child_code)
    assert all(e["run_id"] == accepted.json()["id"] for e in executions)


@pytest.mark.parametrize(
    "notebook_source",
    [
        "import marimo\napp = marimo.App()\n@app.cell\ndef _():\n    x = __file__\n    return (x,)\n"
    ],
    indirect=True,
)
async def test_rename_reactivity_completes_its_run(
    live_host: tuple[Starlette, str, Response],
) -> None:
    app, notebook_id, events = live_host
    session = next(iter(app.state.session_manager.sessions.values()))
    session.instantiate(
        InstantiateNotebookRequest(object_ids=[], values=[], auto_run=True),
        http_request=None,
    )
    await wait_for(
        events,
        lambda response: any(
            r.get("data", {}).get("run", {}).get("state", {}).get("status")
            == "completed"
            for r in response.records
        ),
    )
    before = len(events.records)
    moved = await finished(
        app,
        "PATCH",
        f"/notebooks/{notebook_id}",
        headers=key("rename"),
        body=b'{"path":"renamed.py"}',
    )
    assert moved.status == 200
    await wait_for(
        events,
        lambda response: any(
            r.get("data", {}).get("run", {}).get("state", {}).get("status")
            == "completed"
            for r in response.records[before:]
        ),
    )
    runs = [
        r["data"]["run"]
        for r in events.records[before:]
        if r.get("event") == "run"
    ]
    assert runs[-1]["state"]["outcome"]["kind"] == "succeeded"
    accepted = await finished(
        app,
        "POST",
        f"/notebooks/{notebook_id}/runtime/execute",
        headers=key("after-rename"),
        body=b'{"code":"42"}',
    )
    assert accepted.status == 202
