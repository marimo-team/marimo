# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import copy
from pathlib import Path
from typing import TYPE_CHECKING

import msgspec
import pytest

from marimo._config.config import DEFAULT_CONFIG
from marimo._config.manager import MarimoConfigManager, UserConfigStore
from marimo._core import protocol
from marimo._core.handlers import dispatch_mutation
from marimo._core.operations import Mutations
from marimo._server.extensions import api as extensions
from marimo._server.extensions.configuration import _generated as api
from marimo._server.host.bridge import SessionBridge
from tests._server.host.conftest import FakeSession
from tests._server.host.test_host_bridge import prepare

if TYPE_CHECKING:
    from tests._server.host.conftest import FakeManager


@pytest.fixture
def configured(
    manager: FakeManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    path = tmp_path / "user.toml"
    path.write_text('# Keep this comment\n[display]\ntheme = "light"\n')
    store = UserConfigStore()
    monkeypatch.setattr(store, "get_config_path", lambda: str(path))
    manager.config_manager = MarimoConfigManager(store)
    prepare(manager, tmp_path, "a.py", "b.py")
    (tmp_path / "b.py").write_text("""# /// script
# [tool.marimo.display]
# theme = "dark"
# ///
import marimo
app = marimo.App()
""")
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    bridge.index.refresh()
    bridge.mutations = Mutations(bridge.host)
    yield bridge, path
    bridge.close()


async def update(
    bridge, changes, *, source="user", key="update", notebook_id=None
):
    notebook_id = notebook_id or next(
        record.id
        for record in bridge.host.notebooks.values()
        if record.path == "a.py"
    )
    raw = {
        "operation": api.Set.ID,
        "params": {"notebook_id": notebook_id},
        "headers": {"idempotency-key": key},
        "body": {"source_id": source, "changes": changes},
    }
    call = msgspec.convert(raw, type=api.Call)

    async def handle():
        return await extensions.handle(call, bridge)

    return await dispatch_mutation(
        bridge.mutations,
        call,
        notebook_id=notebook_id,
        key=key,
        handle=handle,
    )


def records(events):
    return [
        event.event.data.marimo_configuration
        for event in events
        if isinstance(event.event, api.MarimoConfigurationEvent)
    ]


@pytest.mark.parametrize("destructive_delete", [None, True, False])
async def test_editor_compatibility_in_resolved_view(
    configured, destructive_delete
):
    bridge, path = configured
    contents = "[completion]\ncopilot = true\n"
    if destructive_delete is not None:
        contents += (
            "[keymap]\ndestructive_delete = "
            f"{str(destructive_delete).lower()}\n"
        )
    path.write_text(contents)
    notebook_id = next(iter(bridge.host.notebooks))
    extension = await bridge.extensions(notebook_id)
    assert extension._configuration is not None
    record = extension._configuration.snapshot()
    assert record.effective_config["completion"]["copilot"] == "github"
    assert record.effective_config["keymap"]["destructive_delete"] is (
        True if destructive_delete is None else destructive_delete
    )
    assert record.source_values["user"] == {
        "completion": {"copilot": True},
        **(
            {"keymap": {"destructive_delete": destructive_delete}}
            if destructive_delete is not None
            else {}
        ),
    }
    origins = {
        tuple(origin.path): origin.source_id for origin in record.provenance
    }
    assert origins[("completion", "copilot")] == "user"
    assert origins[("keymap", "destructive_delete")] == (
        "default" if destructive_delete is None else "user"
    )
    assert path.read_text() == contents


async def test_configuration_snapshots_propagation_replay_and_runtime_lifetime(
    configured,
):
    bridge, _ = configured
    bridge.mutations = Mutations(bridge.host)
    await bridge.open()
    ids = {record.path: record.id for record in bridge.host.notebooks.values()}
    first = await bridge.extensions(ids["a.py"])
    second = await bridge.extensions(ids["b.py"])
    assert first._configuration is not None
    assert second._configuration is not None
    assert bridge.host.peek_notebook(ids["a.py"]).live_runtime is None
    initial = bridge.initial_events(
        None, {"marimo.configuration"}, notebook_id=ids["a.py"]
    )
    assert [event.event.__struct_config__.tag for event in initial] == [
        "marimo.configuration",
        "ready",
    ]
    assert records(initial)[0].effective_config["display"]["theme"] == "light"
    assert (
        second._configuration.snapshot().effective_config["display"]["theme"]
        == "dark"
    )
    cursor = initial[-1].event.id
    events = []
    catalog = []
    unsubscribes = [
        bridge.host.subscribe(catalog.append, kinds={"marimo.configuration"}),
        *(
            bridge.host.subscribe(events.append, notebook_id=nid)
            for nid in ids.values()
        ),
    ]
    change = [{"path": ["display", "theme"], "value": "system"}]
    status, record = await update(bridge, change)
    assert status == 200
    assert record.effective_config["display"]["theme"] == "system"
    # Both complete views change, even when only the sparse user value changes.
    assert (
        first._configuration.snapshot().effective_config["display"]["theme"]
        == "system"
    )
    assert (
        second._configuration.snapshot().effective_config["display"]["theme"]
        == "dark"
    )
    assert (
        second._configuration.snapshot().source_values["user"]["display"][
            "theme"
        ]
        == "system"
    )
    live = [
        event
        for event in events
        if isinstance(event.event, api.MarimoConfigurationEvent)
    ]
    assert len(live) == 2
    assert catalog == []
    assert all(event.event.data.request_id == "update" for event in live)
    assert (
        len(
            records(
                bridge.initial_events(
                    cursor, {"marimo.configuration"}, notebook_id=ids["a.py"]
                )
            )
        )
        == 1
    )
    assert (await update(bridge, change))[0] == 200
    assert len(records(events)) == 2
    reset = bridge.initial_events(
        "expired", {"marimo.configuration"}, notebook_id=ids["a.py"]
    )
    assert [event.event.__struct_config__.tag for event in reset] == [
        "reset",
        "marimo.configuration",
        "ready",
    ]
    assert reset[1].event.data.request_id is msgspec.UNSET
    session = FakeSession(str(bridge.index.file_of(ids["a.py"])))
    first.attach(protocol.RuntimeId("r1"), session)  # type: ignore[arg-type]
    await update(
        bridge, [{"path": ["display", "theme"], "unset": True}], key="unset"
    )
    assert (
        session.commands[-1].config["display"]["theme"]
        == DEFAULT_CONFIG.display.theme
    )
    first.detach()
    assert first._configuration.snapshot() is not None
    assert records(first.snapshot())
    for unsubscribe in unsubscribes:
        unsubscribe()


async def test_configuration_validation_is_atomic_and_preserves_toml(
    configured,
):
    bridge, path = configured
    bridge.mutations = Mutations(bridge.host)
    initial = path.read_text()
    invalid = [
        {"path": ["display", "theme"], "value": "dark"},
        {"path": ["runtime", "output_max_bytes"], "value": "invalid"},
    ]
    status, error = await update(bridge, invalid)
    assert status == 400
    assert error == protocol.InvalidRequestProblem(
        detail="runtime.output_max_bytes: Expected `int`"
    )
    assert path.read_text() == initial
    # A validation failure leaves the idempotency key available for correction.
    status, record = await update(
        bridge, [{"path": ["display", "theme"], "value": "dark"}]
    )
    assert status == 200
    assert record.source_values["user"] == {"display": {"theme": "dark"}}
    assert path.read_text().startswith("# Keep this comment\n")
    assert (
        await update(
            bridge,
            [{"path": ["display", "theme"], "unset": True}],
            key="unset",
        )
    )[0] == 200
    view = (
        await bridge.extensions(next(iter(bridge.host.notebooks)))
    )._configuration
    assert view.snapshot().source_values["user"] == {"display": {}}
    assert (await update(bridge, [], source="default", key="readonly"))[
        0
    ] == 403
    assert (await update(bridge, [], source="missing", key="unknown"))[
        0
    ] == 404
    path.write_text("broken = [")
    assert (
        await update(
            bridge,
            [{"path": ["display", "theme"], "value": "dark"}],
            key="broken",
        )
    )[0] == 500
    assert path.read_text() == "broken = ["


async def test_secret_round_trip_and_failed_activation_keep_persisted_state(
    configured,
):
    bridge, path = configured
    bridge.mutations = Mutations(bridge.host)
    path.write_text('[ai.open_ai]\napi_key = "private-key"\n')
    view = (
        await bridge.extensions(next(iter(bridge.host.notebooks)))
    )._configuration
    assert view is not None
    view.refresh()
    assert (
        view.snapshot().source_values["user"]["ai"]["open_ai"]["api_key"]
        == "********"
    )
    response = await update(
        bridge, [{"path": ["ai", "open_ai", "api_key"], "value": "********"}]
    )
    assert response[0] == 200
    assert "private-key" in path.read_text()
    assert "private-key" not in msgspec.json.encode(response[1]).decode()

    def fail(_command):
        raise RuntimeError("Runtime stopped")

    view.activate = fail
    status, record = await update(
        bridge,
        [{"path": ["display", "theme"], "value": "dark"}],
        key="activation-fails",
    )
    assert status == 200
    assert record.effective_config["display"]["theme"] == "dark"
    assert 'theme = "dark"' in path.read_text()


def test_configuration_writes_require_an_editable_connection(
    client, tmp_path, monkeypatch
):
    from tests._server.api.endpoints.ws_helpers import headers
    from tests._server.conftest import get_user_config_manager
    from tests._server.host.drive import socket_snapshot

    path = tmp_path / "user.toml"
    path.write_text("")
    store = get_user_config_manager(client).user_config_mgr
    monkeypatch.setattr(store, "get_config_path", lambda: str(path))
    store.changed()
    with client.websocket_connect(
        "/ws?session_id=editor", headers=headers("editor")
    ) as editor:
        opening = socket_snapshot(editor)
        notebook_id = next(
            event["data"]["notebook"]["id"]
            for event in opening
            if event["event"] == "notebook"
        )
        with client.websocket_connect(
            "/ws?session_id=viewer&kiosk=true", headers=headers("viewer")
        ) as viewer:
            socket_snapshot(viewer)
            body = {
                "source_id": "user",
                "changes": [{"path": ["display", "theme"], "value": "dark"}],
            }
            prefix = "/api/marimo/v1/extensions/marimo.configuration"
            response = client.patch(
                f"{prefix}/notebooks/{notebook_id}",
                headers={**headers("viewer"), "Idempotency-Key": "denied"},
                json=body,
            )
            assert response.status_code == 403
            assert path.read_text() == ""
            response = client.patch(
                f"{prefix}/notebooks/{notebook_id}",
                headers={**headers("editor"), "Idempotency-Key": "permitted"},
                json=body,
            )
            assert response.status_code == 200
            assert response.json()["source_values"]["user"] == {
                "display": {"theme": "dark"}
            }


async def test_configuration_routes_edits_to_registered_sources(configured):
    from marimo._config.store import MemoryConfigStore

    bridge, path = configured
    workspace = MemoryConfigStore(
        {"display": {"theme": "dark"}},
        source_id="workspace",
        label="Workspace",
    )
    bridge._configuration_manager = bridge._configuration_manager.with_partial(
        workspace
    )
    original_user_file = path.read_text()
    status, record = await update(
        bridge,
        [{"path": ["display", "theme"], "value": "system"}],
        source="workspace",
    )
    assert status == 200
    assert (
        record.source_values["default"]["display"]["theme"]
        == DEFAULT_CONFIG.display.theme
    )
    assert {
        k: v for k, v in record.source_values.items() if k != "default"
    } == {
        "user": {"display": {"theme": "light"}},
        "workspace": {"display": {"theme": "system"}},
        "notebook": {},
    }
    assert record.effective_config["display"]["theme"] == "system"
    assert (
        api.ConfigurationOrigin(
            path=("display", "theme"), source_id="workspace"
        )
        in record.provenance
    )
    assert (
        api.ConfigurationSource(
            id="workspace", label="Workspace", writable=True
        )
        in record.sources
    )
    assert path.read_text() == original_user_file
    status, record = await update(
        bridge,
        [{"path": ["display", "theme"], "unset": True}],
        source="workspace",
        key="unset-workspace",
    )
    assert status == 200
    assert record.effective_config["display"]["theme"] == "light"
    assert record.source_values["workspace"] == {"display": {}}
    # Edits through another writer refresh the retained record too.
    workspace.save_config({"display": {"theme": "dark"}})
    handlers = (
        await bridge.extensions(
            next(
                record.id
                for record in bridge.host.notebooks.values()
                if record.path == "a.py"
            )
        )
    )._configuration
    assert handlers.snapshot().effective_config["display"]["theme"] == "dark"


async def test_configuration_reader_is_read_only(configured):
    from marimo._config.reader import ConfigReader

    class ReadOnlyReader(ConfigReader):
        def read(self):
            return {"display": {"theme": "dark"}}

    bridge, _ = configured
    bridge._configuration_manager = bridge._configuration_manager.with_partial(
        ReadOnlyReader()
    )
    status, _ = await update(
        bridge,
        [{"path": ["display", "theme"], "value": "light"}],
        source="override",
    )
    assert status == 403
    handlers = (
        await bridge.extensions(
            next(
                record.id
                for record in bridge.host.notebooks.values()
                if record.path == "a.py"
            )
        )
    )._configuration
    record = handlers.snapshot()
    assert (
        api.ConfigurationSource(
            id="override", label="Overrides", writable=False
        )
        in record.sources
    )
    assert "override" not in record.source_values
    assert record.effective_config["display"]["theme"] == "dark"


@pytest.mark.parametrize("source", ["user", "workspace"])
async def test_sensitive_collection_placeholders_preserve_and_replace_values(
    configured, source
):
    import tomlkit

    from marimo._config.store import MemoryConfigStore

    bridge, path = configured
    original = {
        "runtime": {"dotenv": ["/private/config.env"]},
        "mcp": {
            "mcpServers": {
                "example": {
                    "url": "https://example.invalid/mcp",
                    "headers": {"Authorization": "test-secret"},
                    "env": {"PRIVATE_KEY": "private-value"},
                }
            }
        },
    }
    if source == "user":
        path.write_text(tomlkit.dumps(original))
        store = bridge._configuration_manager.user_config_mgr
    else:
        store = MemoryConfigStore(
            original, source_id=source, label="Workspace"
        )
        bridge._configuration_manager = (
            bridge._configuration_manager.with_partial(store)
        )
    view = (
        await bridge.extensions(next(iter(bridge.host.notebooks)))
    )._configuration
    snapshot = view.snapshot()
    visible = snapshot.source_values[source]
    assert visible["runtime"]["dotenv"] == "********"
    servers = copy.deepcopy(visible["mcp"]["mcpServers"])
    assert servers["example"]["headers"] == "********"
    assert servers["example"]["env"] == "********"
    assert (
        snapshot.effective_config["mcp"]["mcpServers"]["example"]["headers"]
        == "********"
    )
    assert "test-secret" not in msgspec.json.encode(snapshot).decode()
    assert "PRIVATE_KEY" not in msgspec.json.encode(snapshot).decode()

    servers["example"]["timeout"] = 30
    changes = [
        {"path": ["mcp", "mcpServers"], "value": servers},
        {"path": ["runtime", "dotenv"], "value": "********"},
    ]
    status, _ = await update(bridge, changes, source=source)
    assert status == 200
    saved = store.read()
    assert saved["runtime"]["dotenv"] == original["runtime"]["dotenv"]
    assert saved["mcp"]["mcpServers"]["example"] == {
        **original["mcp"]["mcpServers"]["example"],
        "timeout": 30,
    }

    servers["example"]["timeout"] = "invalid"
    status, error = await update(bridge, changes, source=source, key="invalid")
    assert status == 400
    assert isinstance(error, protocol.InvalidRequestProblem)
    assert store.read() == saved

    servers["example"]["timeout"] = 10
    servers["example"]["headers"] = {"Authorization": "replacement"}
    del servers["example"]["env"]
    status, _ = await update(
        bridge, changes, source=source, key="replace-secrets"
    )
    assert status == 200
    saved_server = store.read()["mcp"]["mcpServers"]["example"]
    assert saved_server["headers"] == {"Authorization": "replacement"}
    assert "env" not in saved_server

    status, _ = await update(
        bridge,
        [
            {"path": ["mcp", "mcpServers"], "value": {}},
            {"path": ["runtime", "dotenv"], "unset": True},
        ],
        source=source,
        key="remove-secrets",
    )
    assert status == 200
    assert store.read()["mcp"]["mcpServers"] == {}
    assert "dotenv" not in store.read()["runtime"]


async def test_collection_placeholders_cannot_restore_secrets_from_other_sources(
    configured,
):
    from marimo._config.store import MemoryConfigStore

    bridge, path = configured
    path.write_text("""[mcp.mcpServers.example]
url = "https://example.invalid/mcp"
[mcp.mcpServers.example.headers]
Authorization = "test-secret"
""")
    workspace = MemoryConfigStore({}, source_id="workspace", label="Workspace")
    bridge._configuration_manager = bridge._configuration_manager.with_partial(
        workspace
    )
    view = (
        await bridge.extensions(next(iter(bridge.host.notebooks)))
    )._configuration
    inherited = view.snapshot().effective_config["mcp"]["mcpServers"]
    assert inherited["example"]["headers"] == "********"
    status, _ = await update(
        bridge,
        [{"path": ["mcp", "mcpServers"], "value": inherited}],
        source="workspace",
    )
    assert status == 400
    assert workspace.read() == {}
    assert "test-secret" in path.read_text()


@pytest.mark.parametrize("nested", [False, True], ids=["scalar", "collection"])
async def test_unresolved_scalar_placeholders_are_not_persisted(
    configured, nested
):
    from marimo._config.store import MemoryConfigStore

    bridge, path = configured
    path.write_text('[ai.open_ai]\napi_key = "test-secret"\n')
    workspace = MemoryConfigStore({}, source_id="workspace", label="Workspace")
    bridge._configuration_manager = bridge._configuration_manager.with_partial(
        workspace
    )
    change = (
        {
            "path": ["ai", "custom_providers"],
            "value": {"example": {"api_key": "********"}},
        }
        if nested
        else {"path": ["ai", "open_ai", "api_key"], "value": "********"}
    )
    status, error = await update(bridge, [change], source="workspace")
    assert status == 400
    assert "No secret exists in this source" in error.detail
    assert workspace.read() == {}
    assert "test-secret" in path.read_text()

    # The placeholder is only reserved at schema-declared secret paths.
    status, _ = await update(
        bridge,
        [{"path": ["ai", "models", "chat_model"], "value": "********"}],
        source="workspace",
        key="non-secret",
    )
    assert status == 200
    assert workspace.read()["ai"]["models"]["chat_model"] == "********"


async def test_unset_false_is_rejected_without_changing_configuration(
    configured,
):
    bridge, path = configured
    previous = path.read_text()
    status, error = await update(
        bridge, [{"path": ["display", "theme"], "unset": False}]
    )
    assert status == 400
    assert "unset must be true" in error.detail
    assert path.read_text() == previous


async def test_notebook_store_edits_preserve_unsaved_host_cells(configured):
    from marimo._ast.load import read_notebook
    from tests._server.host.test_host_bridge import NOTEBOOK, replace_code

    bridge, user_path = configured
    (user_path.parent / "a.py").write_text(NOTEBOOK)
    await bridge.open()
    notebook_id = next(
        record.id
        for record in bridge.host.notebooks.values()
        if record.path == "a.py"
    )
    notebook = await bridge.host.notebook(notebook_id)
    original_user = user_path.read_text()
    (cell,) = notebook.document
    (
        await bridge.edit(
            notebook_id, [replace_code(cell, "x = 2")], request_id="cells"
        )
    ).unwrap()
    status, record = await update(
        bridge,
        [
            {"path": ["display", "notebook_width"], "value": "full"},
            {"path": ["runtime", "sql_output"], "value": "native"},
        ],
        source="notebook",
        key="settings",
        notebook_id=notebook_id,
    )
    assert status == 200
    assert record.source_values["notebook"] == {
        "display": {"notebook_width": "full"},
        "runtime": {"sql_output": "native"},
    }
    assert notebook.document.cell(cell.id).code == "x = 2"
    assert notebook.saved_etag != notebook.document.etag
    path = bridge.index.file_of(notebook_id)
    assert "x = 1" in path.read_text()
    assert user_path.read_text() == original_user
    (
        await bridge.save(
            notebook_id, if_match=[notebook.document.etag], request_id="save"
        )
    ).unwrap()
    assert "x = 2" in path.read_text()
    assert notebook.saved_etag == notebook.document.etag
    assert read_notebook(str(path)).app.options == {}


@pytest.mark.parametrize("decision", ["reload", "overwrite"])
async def test_notebook_settings_preserve_external_change_conflict(
    configured, decision
):
    from marimo._core.errors import DecisionRequired
    from tests._server.host.test_host_bridge import NOTEBOOK, replace_code

    bridge, user_path = configured
    path = user_path.parent / "a.py"
    path.write_text(NOTEBOOK)
    await bridge.open()
    notebook_id = next(
        record.id
        for record in bridge.host.notebooks.values()
        if record.path == "a.py"
    )
    notebook = await bridge.host.notebook(notebook_id)
    (cell,) = notebook.document
    (
        await bridge.edit(
            notebook_id, [replace_code(cell, "x = 2")], request_id="cells"
        )
    ).unwrap()
    document = notebook.document
    saved_etag = notebook.saved_etag
    baseline = bridge._file_texts[notebook_id]
    view = (await bridge.extensions(notebook_id))._configuration
    before = view.snapshot()
    external = NOTEBOOK.replace("x = 1", "x = 3")
    path.write_text(external)
    changes = [{"path": ["display", "notebook_width"], "value": "full"}]

    status, error = await update(
        bridge, changes, source="notebook", notebook_id=notebook_id
    )
    assert status == 409
    assert "changed outside marimo" in error.detail
    assert path.read_text() == external
    assert notebook.document == document
    assert notebook.saved_etag == saved_etag
    assert bridge._file_texts[notebook_id] == baseline
    assert view.snapshot() == before
    with pytest.raises(DecisionRequired):
        (
            await bridge.save(
                notebook_id, if_match=None, request_id="save-conflict"
            )
        ).unwrap()

    (
        await bridge.save(
            notebook_id,
            if_match=None,
            decisions={"file": decision},
            request_id="resolve-conflict",
        )
    ).unwrap()
    status, record = await update(
        bridge,
        changes,
        source="notebook",
        notebook_id=notebook_id,
        key="retry-settings",
    )
    assert status == 200
    assert (
        record.source_values["notebook"]["display"]["notebook_width"] == "full"
    )
    expected = "x = 3" if decision == "reload" else "x = 2"
    assert expected in path.read_text()
    assert notebook.document.cell(cell.id).code == expected
    assert notebook.saved_etag == notebook.document.etag


async def test_settings_write_does_not_adopt_later_external_changes(
    configured, monkeypatch
):
    from marimo._core.errors import DecisionRequired
    from tests._server.host.test_host_bridge import NOTEBOOK

    bridge, user_path = configured
    path = user_path.parent / "a.py"
    path.write_text(NOTEBOOK)
    await bridge.open()
    notebook_id = next(
        record.id
        for record in bridge.host.notebooks.values()
        if record.path == "a.py"
    )
    notebook = await bridge.host.notebook(notebook_id)
    store = bridge._notebook_configs[notebook_id]
    storage = store._file_editor.writer.storage
    write = storage.write

    def external_edit(path, content):
        write(path, content)
        path.write_text(content.replace("x = 1", "x = 3"))

    monkeypatch.setattr(storage, "write", external_edit)
    status, _ = await update(
        bridge,
        [{"path": ["display", "notebook_width"], "value": "full"}],
        source="notebook",
        notebook_id=notebook_id,
    )
    assert status == 200
    assert "x = 1" in bridge._file_texts[notebook_id]
    assert "x = 3" in path.read_text()
    with pytest.raises(DecisionRequired):
        (
            await bridge.save(
                notebook_id, if_match=None, request_id="save-conflict"
            )
        ).unwrap()
    assert "x = 3" in path.read_text()
    assert [cell.code for cell in notebook.document] == ["x = 1"]


async def test_compatibility_settings_refresh_registered_notebook_store(
    configured,
):
    from marimo._config.manager import MarimoConfigManager
    from marimo._config.store import MemoryConfigStore
    from marimo._session.notebook import AppFileManager

    bridge, _ = configured
    await bridge.open()
    notebook_id = next(
        record.id
        for record in bridge.host.notebooks.values()
        if record.path == "a.py"
    )
    path = bridge.index.file_of(notebook_id)
    session = FakeSession(str(path))
    session.app_file_manager = AppFileManager(path)
    session.document = session.app_file_manager.app.cell_manager.document
    session.config_manager = MarimoConfigManager(
        MemoryConfigStore({}, source_id="user", label="User")
    ).with_partial(session.app_file_manager.config_store)
    bridge._manager.sessions["editor"] = session
    await bridge._manager.event_bus.emit_session_created(session)
    handlers = (await bridge.extensions(notebook_id))._configuration
    store = session.app_file_manager.config_store
    assert session.config_manager.stores["notebook"] is store
    activated = []
    handlers.activate = activated.append
    session.app_file_manager.save_app_config({"width": "full"})
    assert (
        handlers.snapshot().source_values["notebook"]["display"][
            "notebook_width"
        ]
        == "full"
    )
    assert activated == []
    status, record = await update(
        bridge,
        [{"path": ["display", "notebook_width"], "value": "columns"}],
        source="notebook",
        key="width",
        notebook_id=notebook_id,
    )
    assert status == 200
    assert record.effective_config["display"]["notebook_width"] == "columns"
    assert (await bridge.host.notebook(notebook_id)).document.app_config == {}
    assert activated == []
    status, _ = await update(
        bridge,
        [{"path": ["runtime", "sql_output"], "value": "native"}],
        source="notebook",
        key="sql",
        notebook_id=notebook_id,
    )
    assert status == 200
    assert activated == []
    status, _ = await update(
        bridge,
        [
            {"path": ["display", "notebook_width"], "value": "full"},
            {"path": ["runtime", "on_cell_change"], "value": "lazy"},
        ],
        source="notebook",
        key="mixed",
        notebook_id=notebook_id,
    )
    assert status == 200
    assert activated == []
    assert (await bridge.host.notebook(notebook_id)).saved_etag == (
        await bridge.host.notebook(notebook_id)
    ).document.etag


async def test_file_watch_refreshes_configuration_snapshot(configured):
    from marimo._session.notebook import AppFileManager

    bridge, _ = configured
    await bridge.open()
    notebook_id = next(
        record.id
        for record in bridge.host.notebooks.values()
        if record.path == "a.py"
    )
    path = bridge.index.file_of(notebook_id)
    handlers = (await bridge.extensions(notebook_id))._configuration
    file_manager = AppFileManager(path)
    store = bridge._notebook_configs[notebook_id]
    file_manager.bind_config_store(store)
    path.write_text('import marimo\napp = marimo.App(width="full")\n')
    file_manager.reload()
    assert handlers.snapshot().source_values["notebook"] == {
        "display": {"notebook_width": "full"}
    }


@pytest.mark.parametrize("tiered", [False, True])
async def test_cache_store_arguments_survive_configuration_round_trip(
    configured, tiered, monkeypatch
):
    import tomlkit

    bridge, path = configured
    monkeypatch.setattr(
        "marimo._config.manager.is_trusted_user_config_path", lambda _: True
    )
    stores = [
        {"type": "rest", "args": {"api_key": "rest-secret"}},
        {"type": "redis", "args": {"password": "redis-secret"}},
    ]
    original = {"cache": {"store": stores if tiered else stores[0]}}
    path.write_text(tomlkit.dumps(original))
    view = (
        await bridge.extensions(next(iter(bridge.host.notebooks)))
    )._configuration
    snapshot = view.snapshot()
    masked = [dict(store, args="********") for store in stores]
    expected = {"store": masked if tiered else masked[0]}
    assert snapshot.source_values["user"]["cache"] == expected
    assert snapshot.effective_config["cache"]["store"] == expected["store"]
    assert "rest-secret" not in msgspec.json.encode(snapshot).decode()
    assert "redis-secret" not in msgspec.json.encode(snapshot).decode()

    status, _ = await update(
        bridge,
        [
            {"path": ["cache", "store"], "value": expected["store"]},
            {"path": ["display", "theme"], "value": "dark"},
        ],
    )
    assert status == 200
    assert bridge._configuration_manager.user_config_mgr.read() == {
        **original,
        "display": {"theme": "dark"},
    }


@pytest.mark.parametrize("filename", ["marimo.toml", "pyproject.toml"])
async def test_project_edits_preserve_other_sources_and_tables(
    configured, filename: str, monkeypatch: pytest.MonkeyPatch
):
    from marimo._config.manager import ProjectConfigReader

    bridge, user = configured
    monkeypatch.setattr(Path, "home", lambda: user.parent)
    project = user.parent / filename
    prefix = "tool.marimo." if filename == "pyproject.toml" else ""
    unrelated = '# Keep this comment\n[project]\nname = "demo"\n'
    project.write_text(unrelated + f'[{prefix}display]\ntheme = "dark"\n')
    reader = ProjectConfigReader(str(user.parent))
    bridge._configuration_manager = bridge._configuration_manager.with_partial(
        reader
    )
    before = user.read_text()
    assert reader.read()["display"]["theme"] == "dark"
    status, record = await update(
        bridge,
        [{"path": ["display", "theme"], "value": "system"}],
        source="project",
    )
    assert status == 200
    assert record.effective_config["display"]["theme"] == "system"
    labels = {source.id: source.label for source in record.sources}
    assert labels["project"] == f"~/{filename}"
    assert labels["user"] == "~/user.toml"
    assert labels["notebook"] == "~/a.py"
    assert record.source_values["project"]["display"]["theme"] == "system"
    assert project.read_text().startswith(unrelated)
    assert 'theme = "system"' in project.read_text()
    status, record = await update(
        bridge,
        [{"path": ["display", "theme"], "unset": True}],
        source="project",
        key="unset-project",
    )
    assert status == 200
    assert record.effective_config["display"]["theme"] == "light"
    assert "theme" not in project.read_text()
    assert user.read_text() == before


async def test_project_provider_keys_are_saved_and_redacted(configured):
    from marimo._config.manager import ProjectConfigReader

    bridge, user = configured
    project = user.parent / "marimo.toml"
    project.write_text("")
    reader = ProjectConfigReader(str(user.parent))
    bridge._configuration_manager = bridge._configuration_manager.with_partial(
        reader
    )
    status, record = await update(
        bridge,
        [
            {"path": ["ai", "open_ai", "api_key"], "value": "example-key"},
            {
                "path": ["ai", "custom_providers"],
                "value": {"example": {"api_key": "custom-key"}},
            },
        ],
        source="project",
    )
    assert status == 200
    saved = reader.read()["ai"]
    assert saved["open_ai"]["api_key"] == "example-key"
    assert saved["custom_providers"]["example"]["api_key"] == "custom-key"
    for config in (record.effective_config, record.source_values["project"]):
        assert config["ai"]["open_ai"]["api_key"] == "********"
        assert (
            config["ai"]["custom_providers"]["example"]["api_key"]
            == "********"
        )
