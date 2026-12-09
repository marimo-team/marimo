# Copyright 2026 Marimo. All rights reserved.
"""A host serving one notebook from a real session and kernel."""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import TYPE_CHECKING, Any

from marimo._config.config import DEFAULT_CONFIG
from marimo._server.host.bridge import SessionBridge
from marimo._server.host.context import HostContext
from marimo._server.main import create_starlette_app
from marimo._server.workspace import SingleFileWorkspace
from marimo._utils.marimo_path import MarimoPath
from tests._server.host.drive import (
    PORT,
    finished,
    request,
    until_ready,
    wait_for,
)
from tests._server.mocks import (
    get_mock_session_manager,
    get_starlette_server_state_init,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from starlette.applications import Starlette

    from marimo._config.types import OnCellChangeType
    from tests._server.host.drive import Response

TOKEN = "execution-test"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def key(value: str) -> dict[str, str]:
    return {**AUTH, "Idempotency-Key": value}


@contextlib.asynccontextmanager
async def open_host(
    tmp_path: Path,
    source: str,
    *,
    on_cell_change: OnCellChangeType = "autorun",
) -> AsyncIterator[tuple[Starlette, str, Response]]:
    """Serve `source` with a started runtime, following its events."""
    manager = get_mock_session_manager()
    file = tmp_path / "notebook.py"
    file.write_text(source)
    manager.workspace = SingleFileWorkspace.from_path(MarimoPath(file))
    manager.redirect_console_to_browser = True
    manager._config_manager = manager._config_manager.with_overrides(
        {
            "runtime": {
                **DEFAULT_CONFIG.runtime.to_dict(),
                "on_cell_change": on_cell_change,
            }
        }
    )
    async with contextlib.AsyncExitStack() as cleanup:
        cleanup.push_async_callback(manager.shutdown)
        app = create_starlette_app(base_url="", enable_auth=True)
        get_starlette_server_state_init(session_manager=manager).apply(
            app.state
        )
        bridge = SessionBridge(manager)
        cleanup.callback(bridge.close)
        await bridge.open()
        app.state.host_context = HostContext(
            bridge=bridge, token=TOKEN, port=PORT
        )
        notebook = next(iter(bridge.host.notebooks.values()))
        events, task, disconnect = request(
            app, "GET", f"/notebooks/{notebook.id}/events", headers=AUTH
        )
        cleanup.push_async_callback(asyncio.wait_for, task, 5)
        cleanup.callback(disconnect)
        started = await finished(
            app,
            "PUT",
            f"/notebooks/{notebook.id}/runtime",
            headers=key("start"),
            # The first request also loads the notebook from disk.
            timeout=15,
        )
        assert started.status == 202
        await wait_for(
            events,
            lambda response: any(
                r.get("data", {})
                .get("runtime", {})
                .get("state", {})
                .get("status")
                == "ready"
                for r in response.records
            ),
            timeout=15,
        )
        yield app, notebook.id, events


def cell_ids(snapshot: Response) -> list[str]:
    return [cell["id"] for cell in snapshot.objects("cell")]


def console_text(stream: Response) -> list[str]:
    return [
        entry["content"]["text"].strip()
        for entry in stream.objects("console")
        if entry["content"].get("kind") == "text"
    ]


@contextlib.asynccontextmanager
async def model_stream(
    app: Starlette, base: str, *, cursor: str | None = None
) -> AsyncIterator[Response]:
    events, task, disconnect = request(
        app,
        "GET",
        f"{base}/events",
        headers=AUTH if cursor is None else {**AUTH, "Last-Event-ID": cursor},
        query="kinds=model",
    )
    try:
        await wait_for(events, until_ready)
        yield events
    finally:
        disconnect()
        await asyncio.wait_for(task, 5)


async def run_cells(
    app: Starlette,
    base: str,
    stream: Response,
    cells: list[str],
    request_id: str,
) -> None:
    result = await finished(
        app,
        "POST",
        f"{base}/runtime/runs",
        headers=key(request_id),
        body=json.dumps({"cells": [{"id": c} for c in cells]}).encode(),
    )
    assert result.status == 202, result.body
    run_id = result.json()["id"]
    await wait_for(
        stream,
        lambda s: any(
            r.get("event") == "run"
            and r["data"]["run"]["id"] == run_id
            and r["data"]["run"]["state"]["status"] == "completed"
            for r in s.records
        ),
    )


async def write_outcome(stream: Response, request_id: str) -> dict[str, Any]:
    def matches(response: Response) -> list[dict[str, Any]]:
        return [
            r["data"]["update"]
            for r in response.records
            if r.get("event") == "model.update"
            and r["data"].get("request_id") == request_id
        ]

    await wait_for(stream, lambda s: bool(matches(s)))
    [update] = matches(stream)
    return update
