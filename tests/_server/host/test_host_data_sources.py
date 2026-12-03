# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from marimo._data.data_source_discovery.discover import discover_data_sources
from marimo._messaging.notification import DataSourcesDiscoveredNotification
from marimo._server.extensions.data_sources import _generated as api
from marimo._server.host.bridge import SessionBridge
from marimo._session.model import SessionMode
from tests._core.conftest import names
from tests._server.api.endpoints.ws_helpers import headers, receive_event
from tests._server.host.conftest import FakeSession
from tests._server.host.test_host_bridge import prepare

if TYPE_CHECKING:
    from pathlib import Path

    from starlette.testclient import TestClient

    from tests._server.host.conftest import FakeManager


async def test_discovery_belongs_to_the_runtime(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path, "a.py")
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    (notebook,) = bridge.host.notebooks.values()
    notebook_id = notebook.id
    kind = "marimo.data_sources"

    def snapshot() -> list[api.DiscoveredDataSources]:
        return [
            e.event.data.marimo_data_sources
            for e in bridge.initial_events(
                None, {kind}, notebook_id=notebook_id
            )
            if isinstance(e.event, api.MarimoDataSourcesEvent)
        ]

    first = FakeSession(str(tmp_path / "a.py"))
    second = FakeSession(str(tmp_path / "a.py"))
    sources = discover_data_sources(
        {"PGHOST": "localhost", "PGDATABASE": "demo", "PGUSER": "editor"}
    )
    try:
        # Adoption can follow kernel startup.
        first.broadcast(DataSourcesDiscoveredNotification(sources))
        loaded = await bridge.bind(notebook_id, first)  # type: ignore[arg-type]
        assert loaded.live_runtime is not None
        (record,) = snapshot()
        assert record.runtime_id == loaded.live_runtime.id
        assert [s.displayName for s in record.sources] == [
            s.display_name for s in sources
        ]
        first.close()
        withdrawn = api.DiscoveredDataSources(
            runtime_id=record.runtime_id, sources=()
        )
        assert snapshot() == [withdrawn]

        await bridge.bind(notebook_id, second)  # type: ignore[arg-type]
        first.broadcast(DataSourcesDiscoveredNotification(sources))
        assert snapshot() == [withdrawn]
        second.broadcast(DataSourcesDiscoveredNotification([]))
        (replacement,) = snapshot()
        assert replacement.runtime_id != record.runtime_id
        assert replacement.sources == ()
        second.close()
        assert snapshot() == [replacement]
    finally:
        bridge.close()


def test_editor_receives_kernel_discovery_without_a_request(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:

    for name in ("PGHOST", "PGUSER", "PGDATABASE"):
        monkeypatch.setenv(name, "discovery-test")
    kind = "marimo.data_sources"
    with client.websocket_connect(
        "/ws?session_id=editor", headers=headers("editor")
    ) as editor:
        record = receive_event(editor, kind)[kind]
        assert record["runtime_id"]
        assert any(
            source["integration"] == "postgres" for source in record["sources"]
        )
        with client.websocket_connect(
            "/ws?session_id=viewer&kiosk=true", headers=headers("viewer")
        ) as viewer:
            assert receive_event(viewer, kind) == {kind: record}


@pytest.mark.parametrize(
    "enable_in_run", [False, True], ids=["edit-only", "run-enabled"]
)
async def test_app_runs_only_extensions_declared_for_run_mode(
    manager: FakeManager, monkeypatch: pytest.MonkeyPatch, enable_in_run: bool
) -> None:
    if enable_in_run:
        monkeypatch.setattr(api, "MODES", frozenset({SessionMode.RUN}))
    manager.mode = SessionMode.RUN
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    session = FakeSession(path=None)
    try:
        notebook = await bridge.adopt(session)  # type: ignore[arg-type]
        assert notebook is not None
        session.broadcast(DataSourcesDiscoveredNotification([]))
        events = bridge.initial_events(
            None,
            {"marimo.data_sources", "marimo.breakpoints"},
            notebook_id=notebook.id,
        )
        assert names(events) == (
            ["marimo.data_sources", "ready"] if enable_in_run else ["ready"]
        )
    finally:
        bridge.close()
