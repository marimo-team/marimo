# Copyright 2026 Marimo. All rights reserved.
"""Session discovery and updates in the host catalog."""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from starlette.datastructures import State

from marimo._config.manager import (
    MarimoConfigManager,
    PyprojectConfigReader,
    ScriptConfigReader,
    UserConfigStore,
)
from marimo._core import protocol
from marimo._core.code import code_fingerprint
from marimo._core.document import DocumentCell
from marimo._core.errors import Conflict, DecisionRequired, PreconditionFailed
from marimo._core.stream import RoutedEvent
from marimo._messaging.notification import (
    CellNotification,
    CompletedRunNotification,
    ExecutionNotification,
    PdbInputNotification,
    StartupProgressNotification,
)
from marimo._runtime.commands import (
    SetBreakpointsCommand,
    UpdateAgentAttachmentsCommand,
)
from marimo._runtime.scratch import SCRATCH_CELL_ID
from marimo._server.api.deps import AppStateBase
from marimo._server.host.bridge import SessionBridge
from marimo._server.host.events import MarimoEvent, MarimoMessage
from marimo._server.models.home import MarimoFile
from marimo._server.workspace import FixedFilesWorkspace
from marimo._session.file_change_handler import (
    EditModeReloadStrategy,
    FileChangeCoordinator,
)
from marimo._session.model import SessionMode
from marimo._session.state.serialize import get_session_cache_file
from marimo._utils.code import hash_code
from marimo._utils.inline_script_metadata import (
    script_metadata_hash_from_filename,
)
from marimo._version import __version__
from tests._core.conftest import names
from tests._server.host.conftest import FakeManager, FakeSession

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any

    from marimo._session.consumer import SessionConsumer


def prepare(manager: FakeManager, root: Path, *names: str) -> None:
    files = []
    for name in names:
        (root / name).write_text("")
        files.append(MarimoFile(name=name, path=str(root / name)))
    manager.workspace = FixedFilesWorkspace(files, directory=str(root))


NOTEBOOK = """import marimo

__generated_with = "0.0.0"
app = marimo.App()

@app.cell
def _():
    x = 1
    return (x,)
"""


async def test_an_adopted_document_is_saved_as_far_as_the_file_goes(
    manager: FakeManager, tmp_path: Path
) -> None:
    from marimo._messaging.notebook import SetCode, Transaction
    from marimo._session.notebook import AppFileManager

    prepare(manager, tmp_path, "saved.py", "edited.py")
    sessions = {}
    for name in ("saved.py", "edited.py"):
        path = tmp_path / name
        path.write_text(NOTEBOOK)
        session = FakeSession(str(path))
        session.document = AppFileManager(str(path)).app.cell_manager.document
        session.app_file_manager.app.config.asdict_difference.return_value = {}
        sessions[name] = manager.sessions[name] = session
    edited = sessions["edited.py"].document
    edited.apply(
        Transaction(
            changes=(SetCode(edited.cell_ids[0], "x = 2"),), source="frontend"
        )
    )
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()

    documents = {}
    for name in ("saved.py", "edited.py"):
        record = bridge.index.notebook_for(str(tmp_path / name))
        assert record is not None
        notebook = await bridge.host.notebook(record.id)
        documents[name] = (notebook.saved_etag, notebook.document.etag)

    # A session showing the file as it is on disk is saved.
    saved, current = documents["saved.py"]
    assert saved == current
    # One with an edit the file lacks is not, and names the file's revision.
    saved, current = documents["edited.py"]
    assert saved != current
    assert saved == documents["saved.py"][1]
    bridge.close()


async def test_sessions_present_and_created_are_adopted(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path, "a.py", "b.py")
    existing = FakeSession(str(tmp_path / "a.py"))
    manager.sessions["browser-1"] = existing
    bridge = SessionBridge(manager)  # type: ignore[arg-type]

    await bridge.open()

    a = bridge.index.notebook_for(str(tmp_path / "a.py"))
    assert a is not None
    runtime = (await bridge.host.notebook(a.id)).runtime
    assert runtime is not None
    assert runtime.state == protocol.RuntimeReady()
    assert existing.consumers[0][1] is False

    created = FakeSession(str(tmp_path / "b.py"))
    await manager.event_bus.emit_session_created(created)  # type: ignore[arg-type]
    b = bridge.index.notebook_for(str(tmp_path / "b.py"))
    assert b is not None
    assert (await bridge.host.notebook(b.id)).runtime is not None

    unknown = FakeSession(str(tmp_path.parent / "elsewhere.py"))
    await manager.event_bus.emit_session_created(unknown)  # type: ignore[arg-type]
    assert unknown.consumers == []
    bridge.close()


async def untitled(
    manager: FakeManager, bridge: SessionBridge
) -> tuple[protocol.NotebookId, FakeSession]:
    """Adopt an editor's session for a notebook that has no file yet."""
    session = FakeSession(path=None)
    manager.sessions["browser"] = session
    await manager.event_bus.emit_session_created(session)  # type: ignore[arg-type]
    (notebook_id,) = bridge.host.notebooks
    return protocol.NotebookId(notebook_id), session


async def running(bridge: SessionBridge, runtime: protocol.Runtime) -> None:
    """Wait for a runtime that was just started to report it is running."""
    reached = asyncio.Event()

    def watch(event: RoutedEvent) -> None:
        if (
            isinstance(event.event, protocol.RuntimeEvent)
            and event.event.data.runtime.id == runtime.id
            and event.event.data.runtime.state == protocol.RuntimeReady()
        ):
            reached.set()

    unsubscribe = bridge.host.subscribe(watch, kinds={"runtime"})
    try:
        await asyncio.wait_for(reached.wait(), 5)
    finally:
        unsubscribe()


async def test_restarting_an_untitled_notebook_keeps_one_notebook(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path)
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    notebook_id, session = await untitled(manager, bridge)
    notebook = await bridge.host.notebook(notebook_id)

    replacement = manager.next_session = FakeSession(path=None)
    await running(bridge, notebook.restart().unwrap())

    assert list(bridge.host.notebooks) == [notebook_id]
    assert bridge._backends[notebook_id].session is replacement
    assert len(replacement.consumers) == 1
    # The editor's tab rejoins the replacement by the key it already has.
    assert manager.starts[-1]["file_key"] == session.initialization_id
    bridge.close()


async def test_an_editor_rejoins_its_untitled_notebook_by_session_key(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path)
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    notebook_id, session = await untitled(manager, bridge)
    notebook = await bridge.host.notebook(notebook_id)
    manager.close_session("browser")
    assert session.closed
    assert notebook.runtime is not None
    assert isinstance(notebook.runtime.state, protocol.RuntimeEnded)
    assert notebook.runtime.state.outcome == protocol.RuntimeStoppedOutcome()

    rejoined = FakeSession(path=None)
    await manager.event_bus.emit_session_created(rejoined)  # type: ignore[arg-type]
    assert list(bridge.host.notebooks) == [notebook_id]
    assert bridge._backends[notebook_id].session is rejoined

    # Another tab's untitled notebook has a key of its own.
    other = FakeSession(path=None)
    other.initialization_id = "__new__other"
    await manager.event_bus.emit_session_created(other)  # type: ignore[arg-type]
    assert len(bridge.host.notebooks) == 2
    bridge.close()


async def test_delete_during_adoption_preserves_the_file_and_session(
    manager: FakeManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(NOTEBOOK)
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(path))
    assert record is not None
    session = FakeSession(str(path))
    started, release, deleting = (
        asyncio.Event(),
        asyncio.Event(),
        asyncio.Event(),
    )
    load = bridge._load

    async def paused_load(
        file: Path,
    ) -> tuple[list[DocumentCell], dict[str, Any]] | None:
        started.set()
        await release.wait()
        return await load(file)

    async def delete() -> None:
        deleting.set()
        await bridge.delete(record.id, request_id="delete")

    monkeypatch.setattr(bridge, "_load", paused_load)
    adoption = asyncio.create_task(
        manager.event_bus.emit_session_created(session)  # type: ignore[arg-type]
    )
    await asyncio.wait_for(started.wait(), 5)
    deletion = asyncio.create_task(delete())
    try:
        # Queue deletion on the file lock before initialization finishes.
        await asyncio.wait_for(deleting.wait(), 5)
        release.set()
        with pytest.raises(Conflict, match="runtime"):
            await asyncio.wait_for(deletion, 5)
        await asyncio.wait_for(adoption, 5)

        notebook = await bridge.host.notebook(record.id)
        assert notebook.runtime is not None
        assert notebook.runtime.state == protocol.RuntimeReady()
        assert path.read_text() == NOTEBOOK
        assert bridge._backends[record.id].session is session
        assert not session.closed
    finally:
        release.set()
        await asyncio.gather(adoption, deletion, return_exceptions=True)
        bridge.close()


async def test_a_subscriber_can_stop_an_adopted_session(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path, "a.py")
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(tmp_path / "a.py"))
    assert record is not None
    notebook = await bridge.host.notebook(record.id)
    session = FakeSession(str(tmp_path / "a.py"))
    manager.sessions["browser"] = session

    def stop_on_starting(event: RoutedEvent) -> None:
        if isinstance(
            event.event, protocol.RuntimeEvent
        ) and event.event.data.runtime.state == protocol.RuntimeStarting(
            message=None
        ):
            notebook.stop().unwrap()

    bridge.host.subscribe(stop_on_starting, kinds={"runtime"})

    await manager.event_bus.emit_session_created(session)  # type: ignore[arg-type]

    assert (session.closed, notebook.live_runtime, manager.sessions) == (
        True,
        None,
        {},
    )
    bridge.close()


@pytest.mark.parametrize("attached", [False, True])
async def test_failed_adoption_detaches_without_closing_the_session(
    manager: FakeManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    attached: bool,
) -> None:
    prepare(manager, tmp_path, "a.py")
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(tmp_path / "a.py"))
    assert record is not None
    notebook = await bridge.host.notebook(record.id)
    session = FakeSession(str(tmp_path / "a.py"))
    connect = session.connect_consumer

    def fail(consumer: SessionConsumer, *, main: bool) -> None:
        if attached:
            connect(consumer, main=main)
        raise RuntimeError("cannot attach")

    monkeypatch.setattr(session, "connect_consumer", fail)

    await manager.event_bus.emit_session_created(session)  # type: ignore[arg-type]

    failed = notebook.runtime
    assert failed is not None
    backend = bridge._backends[record.id]
    assert isinstance(failed.state, protocol.RuntimeEnded)
    assert (
        failed.state.outcome,
        backend.session,
        session.consumers,
        session.closed,
    ) == (
        protocol.RuntimeFailedOutcome(message="cannot attach"),
        None,
        [],
        False,
    )

    replacement = FakeSession(str(tmp_path / "a.py"))
    await manager.event_bus.emit_session_created(replacement)  # type: ignore[arg-type]
    session.close()

    runtime = notebook.runtime
    assert runtime is not None
    assert runtime.id != failed.id
    assert (runtime.state, backend.session) == (
        protocol.RuntimeReady(),
        replacement,
    )
    bridge.close()


async def test_a_rename_keeps_the_notebook_id(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path, "a.py")
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    notebook = bridge.index.notebook_for(str(tmp_path / "a.py"))
    assert notebook is not None
    (tmp_path / "a.py").rename(tmp_path / "renamed.py")
    session = FakeSession(str(tmp_path / "renamed.py"))

    await manager.event_bus.emit_session_notebook_renamed(
        session,  # type: ignore[arg-type]
        str(tmp_path / "a.py"),
    )

    assert bridge.host.notebooks[notebook.id].path == "renamed.py"
    renamed = bridge.index.notebook_for(str(tmp_path / "renamed.py"))
    assert renamed is not None
    assert renamed.id == notebook.id


async def test_session_updates_after_catalog_removal_are_ignored(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path, "a.py")
    session = FakeSession(str(tmp_path / "a.py"))
    manager.sessions["browser"] = session
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(tmp_path / "a.py"))
    assert record is not None
    notebook = await bridge.host.notebook(record.id)
    bridge.index.forget(record.id)
    cursor = bridge.host.events()[-1].event.id
    assert isinstance(cursor, str)

    session.broadcast(
        StartupProgressNotification(
            phase="starting-kernel", logs="", log_mode="append"
        )
    )
    session.close()

    assert names(bridge.host.events(cursor)) == ["ready"]
    assert notebook.runtime is None
    bridge.close()


@pytest.mark.parametrize("cell_id", [SCRATCH_CELL_ID, "a"])
async def test_removed_runs_release_backend_translation_state(
    manager: FakeManager, tmp_path: Path, cell_id: str
) -> None:
    prepare(manager, tmp_path, "a.py")
    session = FakeSession(str(tmp_path / "a.py"))
    manager.sessions["browser"] = session
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    now = 0.0
    bridge.host.clock = lambda: now
    await bridge.open()
    record = bridge.index.notebook_for(str(tmp_path / "a.py"))
    assert record is not None
    backend = bridge._backends[record.id]
    for phase in ("planned", "completed"):
        session.broadcast(
            ExecutionNotification(
                run_id="run",
                execution_id="execution",
                cell_id=cell_id,
                phase=phase,
                code="42",
                code_fingerprint=code_fingerprint("42"),
            )
        )
    session.broadcast(
        CompletedRunNotification(run_id="run", outcome="succeeded")
    )
    retained = {"run"} if cell_id != SCRATCH_CELL_ID else set()
    assert set(backend._translators) == retained
    now = 60
    bridge.host.expire()
    # Cell results are retained, so their translation state stays too.
    retained = {"run"} if cell_id != SCRATCH_CELL_ID else set()
    assert set(backend._translators) == retained
    bridge.index.forget(record.id)
    assert set(backend._translators) == set()
    assert bridge._backends == {}
    bridge.close()


async def test_failed_session_move_preserves_the_notebook(
    manager: FakeManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepare(manager, tmp_path, "a.py")
    source, target = tmp_path / "a.py", tmp_path / "renamed.py"
    session = FakeSession(str(source))
    manager.sessions["browser"] = session
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    notebook = bridge.index.notebook_for(str(source))
    assert notebook is not None
    runtime = (await bridge.host.notebook(notebook.id)).runtime

    async def rename(_session_id: str, _path: str) -> tuple[bool, str | None]:
        return False, "The notebook is busy"

    monkeypatch.setattr(manager, "rename_session", rename, raising=False)
    with pytest.raises(Conflict, match="busy"):
        await bridge.update(notebook.id, target=target, request_id="move")
    assert source.exists()
    assert not target.exists()
    assert bridge.host.notebooks[notebook.id].path == "a.py"
    assert (await bridge.host.notebook(notebook.id)).runtime is runtime
    bridge.close()


async def test_editor_transactions_reach_the_host_document(
    manager: FakeManager, tmp_path: Path
) -> None:
    from marimo._ast.cell import CellConfig
    from marimo._messaging.notebook import (
        NotebookCell,
        NotebookDocument,
        SetCode,
        Transaction,
    )
    from marimo._messaging.notification import (
        NotebookDocumentTransactionNotification,
    )
    from marimo._types.ids import CellId_t

    prepare(manager, tmp_path, "a.py")
    session = FakeSession(str(tmp_path / "a.py"))
    session.document = NotebookDocument(
        [NotebookCell(CellId_t("Hbol"), "x = 1", "_", CellConfig())]
    )
    manager.sessions["browser-1"] = session
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(tmp_path / "a.py"))
    assert record is not None
    events: list[RoutedEvent] = []
    bridge.host.subscribe(events.append, notebook_id=record.id)

    # The document comes from the session, ids included.
    notebook = await bridge.host.notebook(record.id)
    document = notebook.document
    assert [c.id for c in document] == ["Hbol"]

    # A frontend edit reaches the host document, and the app config as
    # the session reports it comes along.
    applied = session.document.apply(
        Transaction(
            changes=(SetCode(CellId_t("Hbol"), "x = 2"),), source="frontend"
        )
    )
    session.app_file_manager.app.config.asdict_difference.return_value = {
        "app_title": "Notebook"
    }
    session.broadcast(
        NotebookDocumentTransactionNotification(transaction=applied)
    )

    cell = notebook.document.cell("Hbol")
    assert cell is not None
    assert cell.code == "x = 2"
    assert notebook.document.app_config == {"app_title": "Notebook"}
    assert names(events)[-2:] == ["cell", "document"]
    bridge.close()


async def test_host_edits_reach_the_session_as_one_transaction(
    manager: FakeManager, tmp_path: Path
) -> None:
    from marimo._ast.cell import CellConfig
    from marimo._messaging.notebook import (
        CreateCell,
        NotebookCell,
        NotebookDocument,
        ReorderCells,
        SetCode,
        Transaction,
    )
    from marimo._messaging.notification import (
        NotebookDocumentTransactionNotification,
    )
    from marimo._types.ids import CellId_t

    prepare(manager, tmp_path, "a.py")
    existing_id, new_id = CellId_t("Hbol"), CellId_t("new")
    session = FakeSession(str(tmp_path / "a.py"))
    session.document = NotebookDocument(
        [NotebookCell(existing_id, "x = 1", "_", CellConfig())]
    )
    manager.sessions["browser-1"] = session
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(tmp_path / "a.py"))
    assert record is not None
    notebook = await bridge.host.notebook(record.id)
    events: list[RoutedEvent] = []
    bridge.host.subscribe(events.append, notebook_id=record.id)

    response = (
        await bridge.edit(
            record.id,
            [
                protocol.ReplaceCell(
                    base_etag="*",
                    cell=protocol.CellInput(
                        id=protocol.CellId(existing_id), code="x = 2"
                    ),
                ),
                protocol.CreateCell(
                    cell=protocol.CellInput(
                        id=protocol.CellId(new_id), code="y = x"
                    ),
                ),
            ],
            request_id="edit-1",
        )
    ).unwrap()

    assert session.notifications == [
        NotebookDocumentTransactionNotification(
            transaction=Transaction(
                changes=(
                    SetCode(cell_id=existing_id, code="x = 2"),
                    CreateCell(
                        cell_id=new_id,
                        code="y = x",
                        name="_",
                        config=CellConfig(),
                        after=existing_id,
                    ),
                    ReorderCells(cell_ids=(existing_id, new_id)),
                ),
                source="host",
                version=1,
            )
        )
    ]
    expected_cells = [(existing_id, "x = 2"), (new_id, "y = x")]
    assert session.document.version == 1
    assert [(c.id, c.code) for c in session.document.cells] == expected_cells

    # The session echo stays internal. The host publishes the edit once.
    updated, created, document = (event.event for event in events)
    assert isinstance(updated, protocol.CellEvent)
    assert isinstance(created, protocol.CellEvent)
    assert isinstance(document, protocol.DocumentEvent)
    published_cells = [
        (e.data.cell.id, e.data.cell.code) for e in (updated, created)
    ]
    assert published_cells == expected_cells
    assert all(
        e.data.request_id == "edit-1" for e in (updated, created, document)
    )
    assert set(response.cells) == {existing_id, new_id}
    assert document.data.document == response.document
    assert response.document.order == (existing_id, new_id)
    assert notebook.document.etag == response.document.etag
    assert (tmp_path / "a.py").read_text() == ""
    bridge.close()


async def test_edit_response_includes_app_config_mirrored_from_the_session(
    manager: FakeManager, tmp_path: Path
) -> None:
    from marimo._session.notebook import AppFileManager

    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(NOTEBOOK)
    session = FakeSession(str(path))
    session.document = AppFileManager(str(path)).app.cell_manager.document
    manager.sessions["browser-1"] = session
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    try:
        record = bridge.index.notebook_for(str(path))
        assert record is not None
        notebook = await bridge.host.notebook(record.id)
        session.app_file_manager.app.config.asdict_difference.return_value = {
            "app_title": "Notebook"
        }

        response = (
            await bridge.edit(
                record.id,
                [
                    protocol.CreateCell(
                        cell=protocol.CellInput(
                            id=protocol.CellId("new"), code="y = 2"
                        ),
                    )
                ],
                request_id="edit-1",
            )
        ).unwrap()

        assert response.document.app_config == {"app_title": "Notebook"}
        assert response.document.etag == notebook.document.etag
    finally:
        bridge.close()


async def test_a_new_session_replaces_a_read_without_host_edits(
    manager: FakeManager, tmp_path: Path
) -> None:
    from marimo._session.notebook import AppFileManager

    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(NOTEBOOK)
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(path))
    assert record is not None
    notebook = await bridge.host.notebook(record.id)
    document = notebook.document
    events: list[RoutedEvent] = []
    bridge.host.subscribe(events.append, notebook_id=record.id)

    # The file changes after the host read it, then a session opens it.
    path.write_text(NOTEBOOK.replace("x = 1", "x = 2"))
    session = FakeSession(str(path))
    session.document = AppFileManager(str(path)).app.cell_manager.document
    await manager.event_bus.emit_session_created(session)  # type: ignore[arg-type]

    assert [cell.code for cell in notebook.document] == ["x = 2"]
    assert notebook.saved_etag == notebook.document.etag
    assert names(events)[-3:] == ["cell", "document", "runtime"]
    assert session.notifications == []
    bridge.close()


async def test_a_document_read_earlier_is_read_again_from_its_file(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(NOTEBOOK)
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    notebook = await bridge.notebook_at(str(path))
    assert notebook is not None
    # An editor saved the cell under an id of its own, then left.
    (cell,) = notebook.document
    notebook.replace(
        [DocumentCell(protocol.CellId("mine"), "x = 2", "_", cell.config)],
        notebook.document.app_config,
        saved=True,
    )
    path.write_text(NOTEBOOK.replace("x = 1", "x = 2"))

    assert await bridge.notebook_at(str(path)) is notebook
    assert [(cell.id, cell.code) for cell in notebook.document] == [
        ("Hbol", "x = 2")
    ]
    assert notebook.saved_etag == notebook.document.etag
    bridge.close()


async def test_host_edits_outlast_a_file_changed_since_it_was_read(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(NOTEBOOK)
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    notebook = await bridge.notebook_at(str(path))
    assert notebook is not None
    (cell,) = notebook.document
    edited = await bridge.edit(
        notebook.id,
        [
            protocol.ReplaceCell(
                base_etag="*",
                cell=protocol.CellInput(id=cell.id, code="x = 3"),
            )
        ],
        request_id="r1",
    )
    assert edited.ok

    path.write_text(NOTEBOOK.replace("x = 1", "x = 2"))

    assert await bridge.notebook_at(str(path)) is notebook
    assert [cell.code for cell in notebook.document] == ["x = 3"]
    bridge.close()


async def test_a_new_session_adopts_unsaved_host_edits(
    manager: FakeManager, tmp_path: Path
) -> None:
    from marimo._ast.cell import CellConfig
    from marimo._messaging.notebook import NotebookCell, NotebookDocument
    from marimo._types.ids import CellId_t

    def editor_cell(cell: protocol.Cell) -> NotebookCell:
        return NotebookCell(
            CellId_t(cell.id), cell.code, cell.name, CellConfig()
        )

    prepare(manager, tmp_path, "a.py")
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(tmp_path / "a.py"))
    assert record is not None
    notebook = await bridge.host.notebook(record.id)
    document = notebook.document
    session = FakeSession(str(tmp_path / "a.py"))
    session.document = NotebookDocument(editor_cell(c) for c in document)
    (
        await bridge.edit(
            record.id,
            [
                protocol.CreateCell(
                    cell=protocol.CellInput(
                        id=protocol.CellId("new"), code="unsaved = 42"
                    ),
                )
            ],
            request_id="edit-before-session",
        )
    ).unwrap()

    await manager.event_bus.emit_session_created(session)  # type: ignore[arg-type]

    assert [(c.id, c.code) for c in session.document.cells] == [
        (c.id, c.code) for c in notebook.document
    ]
    assert notebook.saved_etag != notebook.document.etag
    assert "unsaved" not in (tmp_path / "a.py").read_text()
    bridge.close()


async def test_stored_results_are_on_the_stream_without_a_runtime(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(NOTEBOOK)
    # An earlier session of this notebook left its outputs on disk.
    cache = get_session_cache_file(path)
    cache.parent.mkdir(parents=True)
    cache.write_text(
        json.dumps(
            {
                "version": "1",
                "metadata": {
                    "marimo_version": __version__,
                    "script_metadata_hash": None,
                },
                "cells": [
                    {
                        "id": "earlier",
                        "code_hash": hash_code("x = 1"),
                        "outputs": [
                            {"type": "data", "data": {"text/plain": "1"}}
                        ],
                        "console": [],
                    }
                ],
            }
        )
    )
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(path))
    assert record is not None

    notebook = await bridge.host.notebook(record.id)

    assert notebook.runtime is None
    (cell,) = notebook.document
    result = notebook.executions.current(cell.id)
    assert result is not None
    assert result.output is not None
    assert result.output.media == protocol.Media(
        mimetype="text/plain", data="1"
    )
    events = bridge.host.events(notebook_id=record.id)
    assert [
        event.event.data.execution
        for event in events
        if isinstance(event.event, protocol.ExecutionEvent)
    ] == [result.execution]
    assert [
        event.event.data.output
        for event in events
        if isinstance(event.event, protocol.OutputEvent)
    ] == [result.output]
    bridge.close()


@pytest.mark.parametrize("serve_stored", [True, False])
@pytest.mark.parametrize("notebook_override", [None, True, False])
async def test_an_app_starts_from_stored_results_only_when_configured(
    manager: FakeManager,
    tmp_path: Path,
    serve_stored: bool,
    notebook_override: bool | None,
) -> None:
    from marimo._session.notebook import AppFileManager

    path = tmp_path / "app.py"
    metadata = ""
    if notebook_override is not None:
        metadata = (
            "# /// script\n"
            "# [tool.marimo.runtime]\n"
            f"# serve_cached_sessions_in_apps = {str(notebook_override).lower()}\n"
            "# ///\n"
        )
    path.write_text(metadata + NOTEBOOK)
    (tmp_path / "pyproject.toml").write_text(
        "[tool.marimo.runtime]\n"
        f"serve_cached_sessions_in_apps = {str(serve_stored).lower()}\n"
    )
    cache = get_session_cache_file(path)
    cache.parent.mkdir(parents=True)
    cache.write_text(
        json.dumps(
            {
                "version": "1",
                "metadata": {
                    "marimo_version": __version__,
                    "script_metadata_hash": script_metadata_hash_from_filename(
                        str(path)
                    ),
                },
                "cells": [
                    {
                        "id": "earlier",
                        "code_hash": hash_code("x = 1"),
                        "outputs": [
                            {"type": "data", "data": {"text/plain": "1"}}
                        ],
                        "console": [],
                    }
                ],
            }
        )
    )
    manager.mode = SessionMode.RUN
    config = MarimoConfigManager(
        UserConfigStore(), PyprojectConfigReader(str(tmp_path))
    )
    bridge = SessionBridge(manager, config)  # type: ignore[arg-type]
    await bridge.open()
    session = FakeSession(str(path))
    session.document = AppFileManager(str(path)).app.cell_manager.document
    session.config_manager.get_config.return_value = config.with_partial(
        ScriptConfigReader(str(path))
    ).get_config()

    notebook = await bridge.adopt(session)  # type: ignore[arg-type]

    assert notebook is not None
    (cell,) = notebook.document
    expected = serve_stored if notebook_override is None else notebook_override
    assert (notebook.executions.current(cell.id) is not None) is expected
    bridge.close()


async def test_an_edit_reaches_the_kernel_as_one_command(
    manager: FakeManager, tmp_path: Path
) -> None:
    from marimo._runtime.commands import EditCellsCommand
    from marimo._session.notebook import AppFileManager

    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(
        NOTEBOOK + "@app.cell\ndef _(x):\n    y = x\n    return (y,)\n"
    )
    session = FakeSession(str(path))
    session.document = AppFileManager(str(path)).app.cell_manager.document
    manager.sessions["browser-1"] = session
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    assert session.commands == [
        UpdateAgentAttachmentsCommand(attachments=()),
        SetBreakpointsCommand(breakpoints={}),
    ]
    session.commands.clear()
    record = bridge.index.notebook_for(str(path))
    assert record is not None
    first, second = (await bridge.host.notebook(record.id)).document

    (
        await bridge.edit(
            record.id,
            [
                protocol.ReplaceCell(
                    base_etag=first.etag,
                    cell=protocol.CellInput(
                        id=first.id,
                        code=first.code,
                        config=protocol.CellConfigInput(disabled=True),
                    ),
                ),
                protocol.DeleteCell(id=second.id, base_etag=second.etag),
                protocol.CreateCell(
                    cell=protocol.CellInput(
                        id=protocol.CellId("new"),
                        code="z = 1",
                        config=protocol.CellConfigInput(hide_code=True),
                    ),
                ),
            ],
            request_id="edit-1",
        )
    ).unwrap()

    default = {
        "column": None,
        "disabled": False,
        "hide_code": False,
        "expand_output": False,
    }
    assert session.commands == [
        EditCellsCommand(
            codes={"new": "z = 1"},
            configs={
                first.id: {**default, "disabled": True},
                "new": {**default, "hide_code": True},
            },
            delete_ids=[second.id],
        )
    ]

    # Changed code reaches the kernel without a run.
    (
        await bridge.edit(
            record.id,
            [
                protocol.ReplaceCell(
                    base_etag="*",
                    cell=protocol.CellInput(
                        id=protocol.CellId("new"),
                        code="z = 2",
                        config=protocol.CellConfigInput(hide_code=True),
                    ),
                )
            ],
            request_id="edit-2",
        )
    ).unwrap()
    assert session.commands[1:] == [
        EditCellsCommand(codes={"new": "z = 2"}, configs={}, delete_ids=[])
    ]
    bridge.close()


def replace_code(cell: DocumentCell, code: str) -> protocol.ReplaceCell:
    return protocol.ReplaceCell(
        base_etag=cell.etag, cell=protocol.CellInput(id=cell.id, code=code)
    )


async def test_watched_file_updates_the_saved_revision(
    manager: FakeManager, tmp_path: Path
) -> None:
    from marimo._session.notebook import AppFileManager

    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(NOTEBOOK)
    editor = FakeSession(str(path))
    editor.app_file_manager = AppFileManager(str(path))
    editor.document = editor.app_file_manager.app.cell_manager.document
    manager.sessions["browser"] = editor
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    try:
        (record,) = bridge.host.notebooks.values()
        notebook = await bridge.host.notebook(record.id)
        session = bridge.session_for_notebook(record.id)
        assert session is not None
        watcher = FileChangeCoordinator(
            EditModeReloadStrategy(session.config_manager)
        )

        path.write_text(NOTEBOOK.replace("x = 1", "x = 2"))
        await watcher.handle_change(path, session)
        (cell,) = notebook.document
        assert cell.code == "x = 2"
        assert notebook.saved_etag == notebook.document.etag

        edited = (
            await bridge.edit(
                record.id, [replace_code(cell, "x = 3")], request_id="edit"
            )
        ).unwrap()
        assert edited.document.saved_etag != edited.document.etag

        # The file now matches the editor, so the reload has no cell changes.
        path.write_text(NOTEBOOK.replace("x = 1", "x = 3"))
        await watcher.handle_change(path, session)
        assert notebook.saved_etag == edited.document.etag
    finally:
        bridge.close()


async def test_save_writes_the_cells_and_keeps_the_app_config(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(
        NOTEBOOK.replace("marimo.App()", 'marimo.App(width="full")')
    )
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(path))
    assert record is not None
    notebook = await bridge.host.notebook(record.id)
    document = notebook.document
    (cell,) = document
    events: list[RoutedEvent] = []
    bridge.host.subscribe(events.append, notebook_id=record.id)

    edited = (
        await bridge.edit(
            record.id, [replace_code(cell, "x = 2")], request_id="edit-1"
        )
    ).unwrap()
    assert edited.document.saved_etag != edited.document.etag

    with pytest.raises(PreconditionFailed) as stale:
        (
            await bridge.save(
                record.id, if_match=["stale"], request_id="save-0"
            )
        ).unwrap()
    assert stale.value.index == 0
    assert "x = 2" not in path.read_text()

    saved = (
        await bridge.save(
            record.id, if_match=[edited.document.etag], request_id="save-1"
        )
    ).unwrap()

    assert (
        saved.document.saved_etag
        == saved.document.etag
        == edited.document.etag
    )
    assert saved.cells == {}
    text = path.read_text()
    assert "x = 2" in text
    assert 'width="full"' in text
    assert names(events)[-1] == "document"
    assert events[-1].event.data.request_id == "save-1"  # type: ignore[union-attr]
    bridge.close()


@pytest.mark.parametrize("attached", [False, True])
async def test_saving_keeps_an_edit_made_while_the_file_is_written(
    manager: FakeManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    attached: bool,
) -> None:
    from marimo._session.notebook import AppFileManager

    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(NOTEBOOK)
    session = None
    if attached:
        session = FakeSession(str(path))
        session.app_file_manager = AppFileManager(str(path))
        session.document = session.app_file_manager.app.cell_manager.document
        manager.sessions["browser-1"] = session
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(path))
    assert record is not None
    notebook = await bridge.host.notebook(record.id)
    document = notebook.document
    (cell,) = document
    written = notebook.document.etag

    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original = AppFileManager.save_from_cells

    def save(self: AppFileManager, cells: Any, **kwargs: Any) -> str:
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        return original(self, cells, **kwargs)

    monkeypatch.setattr(AppFileManager, "save_from_cells", save)
    saving = asyncio.ensure_future(
        bridge.save(record.id, if_match=None, request_id="save-1")
    )
    try:
        await asyncio.wait_for(started.wait(), 5)
        edited = (
            await bridge.edit(
                record.id, [replace_code(cell, "x = 2")], request_id="edit-1"
            )
        ).unwrap()
        version = session.document.version if session is not None else None
    finally:
        release.set()
    saved = (await asyncio.wait_for(saving, 5)).unwrap()

    # The file has the snapshot; the host keeps the edit, unsaved.
    assert saved.document.etag == edited.document.etag
    assert saved.document.saved_etag == written
    assert notebook.saved_etag != notebook.document.etag
    assert "x = 1" in path.read_text()
    assert "x = 2" not in path.read_text()
    if session is not None:
        assert [c.code for c in session.document.cells] == ["x = 2"]
        assert session.document.version == version
    bridge.close()


async def test_save_with_a_session_writes_through_the_editors_file_manager(
    manager: FakeManager, tmp_path: Path
) -> None:
    from marimo._session.notebook import AppFileManager

    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(NOTEBOOK)
    session = FakeSession(str(path))
    session.app_file_manager = AppFileManager(str(path))
    session.document = session.app_file_manager.app.cell_manager.document
    manager.sessions["browser-1"] = session
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(path))
    assert record is not None
    notebook = await bridge.host.notebook(record.id)
    document = notebook.document
    (cell,) = document
    # The editor wrote once, so its manager remembers what is on disk.
    session.app_file_manager.save_from_cells(list(session.document.cells))
    events: list[RoutedEvent] = []
    bridge.host.subscribe(events.append, notebook_id=record.id)

    edited = (
        await bridge.edit(
            record.id, [replace_code(cell, "x = 2")], request_id="edit-1"
        )
    ).unwrap()
    saved = (
        await bridge.save(record.id, if_match=None, request_id="save-1")
    ).unwrap()

    assert saved.document.saved_etag == edited.document.etag
    text = path.read_text()
    assert "x = 2" in text
    # The editor's record of the last write is the host's write, so its
    # watcher ignores it and its next write of other content proceeds.
    assert session.app_file_manager.content_matches_last_save(text)
    # The write is published once, under the request that asked for it,
    # not again when the editor's manager reports it.
    published = [
        e
        for e in events
        if isinstance(e.event, protocol.DocumentEvent)
        and e.event.data.document.saved_etag == saved.document.etag  # type: ignore[union-attr]
    ]
    assert [e.event.data.request_id for e in published] == ["save-1"]  # type: ignore[union-attr]
    bridge.close()


async def test_the_editor_changing_the_app_config_is_mirrored(
    manager: FakeManager, tmp_path: Path
) -> None:
    from marimo._session.notebook import AppFileManager

    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(NOTEBOOK)
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(path))
    assert record is not None
    notebook = await bridge.host.notebook(record.id)
    session = FakeSession(str(path))
    session.app_file_manager = AppFileManager(str(path))
    session.document = session.app_file_manager.app.cell_manager.document
    manager.sessions["browser-1"] = session
    await manager.event_bus.emit_session_created(session)  # type: ignore[arg-type]
    events: list[RoutedEvent] = []
    bridge.host.subscribe(events.append, notebook_id=record.id)
    assert notebook.document.app_config == {}

    # The legacy endpoint changes the config in the session and writes
    # the file; the host document follows, and the write counts as saved.
    session.app_file_manager.save_app_config({"app_title": "Notebook"})

    assert notebook.document.app_config == {"app_title": "Notebook"}
    assert notebook.saved_etag == notebook.document.etag
    # One revision for the change, one for the write, then the store update.
    assert names(events) == ["document", "document"]
    last = events[-1].event.data.document  # type: ignore[union-attr]
    assert last.saved_etag == last.etag
    assert 'app_title="Notebook"' in path.read_text()

    manager.close_session("browser-1")
    assert session.app_file_manager.on_config_changed is None
    bridge.close()


async def test_the_editor_saving_marks_the_host_document_saved(
    manager: FakeManager, tmp_path: Path
) -> None:
    from marimo._ast.cell import CellConfig
    from marimo._core.document import Document
    from marimo._messaging.notebook import NotebookCell
    from marimo._server.host.document import sources
    from marimo._session.notebook import AppFileManager
    from marimo._types.ids import CellId_t

    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(NOTEBOOK)
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(path))
    assert record is not None
    notebook = await bridge.host.notebook(record.id)
    document = notebook.document
    session = FakeSession(str(path))
    session.app_file_manager = AppFileManager(str(path))
    session.document = session.app_file_manager.app.cell_manager.document
    manager.sessions["browser-1"] = session
    await manager.event_bus.emit_session_created(session)  # type: ignore[arg-type]
    (cell,) = session.document.cells
    before = notebook.document.etag

    # The editor writes new content the host has not mirrored yet.
    cells = [NotebookCell(CellId_t(cell.id), "x = 2", cell.name, CellConfig())]
    session.app_file_manager.save_from_cells(cells)

    written = Document(
        sources(cells), session.app_file_manager.app.config.asdict_difference()
    ).etag
    assert notebook.saved_etag == written
    assert notebook.document.etag == before != written

    # Once the session goes away, its writes are no longer the host's,
    # and the file as the editor left it is what the host compares to.
    manager.close_session("browser-1")
    assert session.app_file_manager.on_persisted is None
    saved = (
        await bridge.save(record.id, if_match=None, request_id="save-1")
    ).unwrap()
    assert saved.document.saved_etag == saved.document.etag
    assert "x = 1" in path.read_text()
    path.write_text(path.read_text().replace("x = 1", "x = 3"))
    with pytest.raises(DecisionRequired):
        (
            await bridge.save(record.id, if_match=None, request_id="save-2")
        ).unwrap()
    bridge.close()


@pytest.mark.parametrize("error", [OSError, UnicodeError])
async def test_save_refuses_to_overwrite_when_the_file_cannot_be_read(
    manager: FakeManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: type[Exception],
) -> None:
    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(NOTEBOOK)
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(path))
    assert record is not None
    notebook = await bridge.host.notebook(record.id)
    before = notebook.document
    external = NOTEBOOK.replace("x = 1", "x = 2")
    path.write_text(external)

    def unreadable(_file: Path) -> str:
        raise error("The change check failed, but the file is writable")

    monkeypatch.setattr("marimo._server.host.bridge._read_text", unreadable)
    try:
        with pytest.raises(Conflict, match="could not be read"):
            (
                await bridge.save(
                    record.id, if_match=None, request_id="save-1"
                )
            ).unwrap()
        assert path.read_text() == external
        assert notebook.document == before
    finally:
        bridge.close()


async def test_save_without_a_file_baseline_requires_a_decision(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(NOTEBOOK)
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(path))
    assert record is not None
    await bridge.host.notebook(record.id)
    bridge._file_texts.pop(record.id)
    external = NOTEBOOK.replace("x = 1", "x = 2")
    path.write_text(external)
    try:
        with pytest.raises(DecisionRequired):
            (
                await bridge.save(
                    record.id, if_match=None, request_id="save-1"
                )
            ).unwrap()
        assert path.read_text() == external

        reloaded = (
            await bridge.save(
                record.id,
                if_match=None,
                decisions={"file": "reload"},
                request_id="save-2",
            )
        ).unwrap()
        assert reloaded.document.saved_etag == reloaded.document.etag
        assert path.read_text() == external
        assert bridge._file_texts[record.id] == external
    finally:
        bridge.close()


async def test_reloading_refuses_to_drop_an_edit_made_while_reading(
    manager: FakeManager, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(NOTEBOOK)
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    record = bridge.index.notebook_for(str(path))
    assert record is not None
    notebook = await bridge.host.notebook(record.id)
    document = notebook.document
    (cell,) = document
    path.write_text(NOTEBOOK.replace("x = 1", "x = 2"))

    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original = SessionBridge._read

    def read(self: SessionBridge, file: Path) -> Any:
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        return original(self, file)

    monkeypatch.setattr(SessionBridge, "_read", read)
    reloading = asyncio.ensure_future(
        bridge.save(
            record.id,
            if_match=None,
            decisions={"file": "reload"},
            request_id="save-1",
        )
    )
    try:
        await asyncio.wait_for(started.wait(), 5)
        edited = (
            await bridge.edit(
                record.id, [replace_code(cell, "x = 3")], request_id="edit-1"
            )
        ).unwrap()
    finally:
        release.set()

    with pytest.raises(PreconditionFailed) as conflict:
        (await asyncio.wait_for(reloading, 5)).unwrap()
    assert conflict.value.document == edited.document
    assert notebook.document.cell(cell.id).code == "x = 3"  # type: ignore[union-attr]
    bridge.close()


async def test_session_notifications_join_the_notebook_stream_once(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path, "a.py", "b.py")
    session = FakeSession(str(tmp_path / "a.py"))
    manager.sessions["browser"] = session
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    a = bridge.index.notebook_for(str(tmp_path / "a.py"))
    b = bridge.index.notebook_for(str(tmp_path / "b.py"))
    assert a is not None
    assert b is not None

    first: list[RoutedEvent] = []
    second: list[RoutedEvent] = []
    catalog: list[RoutedEvent] = []
    other: list[RoutedEvent] = []
    filtered: list[RoutedEvent] = []
    bridge.host.subscribe(first.append, notebook_id=a.id)
    bridge.host.subscribe(second.append, notebook_id=a.id)
    bridge.host.subscribe(catalog.append)
    bridge.host.subscribe(other.append, notebook_id=b.id)
    bridge.host.subscribe(filtered.append, notebook_id=a.id, kinds={"marimo"})

    progress = StartupProgressNotification(
        phase="starting-kernel", logs="", log_mode="replace"
    )
    planned = ExecutionNotification(
        run_id="run-1",
        execution_id="execution-1",
        cell_id="cell-1",
        phase="planned",
        code="x = 1",
        code_fingerprint=code_fingerprint("x = 1"),
    )
    cell = CellNotification(cell_id="cell-1", status="queued")
    prompt = PdbInputNotification(cell_id="cell-1", input_id="p1")
    session.broadcast(progress)
    session.broadcast(planned)
    session.broadcast(cell)
    session.broadcast(prompt)
    session.session_view.snapshot_notifications.return_value = [
        cell,
        prompt,
        progress,
    ]
    assert [e.event.data for e in bridge.session_snapshot(a.id)] == [
        MarimoMessage(progress)
    ]

    session.session_view.snapshot_notifications.assert_called_once_with(
        scope="host"
    )

    assert first == second
    assert catalog == other == []
    assert filtered == [e for e in first if isinstance(e.event, MarimoEvent)]
    assert [(e.run_id, e.event.data) for e in filtered] == [
        (None, MarimoMessage(progress)),
    ]
    bridge.close()


async def test_session_notebook_lookup_boundaries(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path, "a.py")
    saved = FakeSession(str(tmp_path / "a.py"))
    unsaved = FakeSession(None)
    outside = FakeSession(str(tmp_path.parent / "outside.py"))
    manager.sessions.update(saved=saved, unsaved=unsaved, outside=outside)
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    notebook = bridge.notebook_for_session(saved)  # type: ignore[arg-type]
    assert notebook is not None
    assert bridge.notebook_for_session(unsaved) is not None  # type: ignore[arg-type]
    assert bridge.notebook_for_session(outside) is None  # type: ignore[arg-type]
    assert (
        bridge.notebook_for_session(FakeSession(str(tmp_path / "a.py")))
        is None
    )  # type: ignore[arg-type]
    saved.close()
    assert bridge.notebook_for_session(saved) is None  # type: ignore[arg-type]
    bridge.close()


@pytest.mark.parametrize("mode", ["edit", "run"])
def test_app_state_without_host_has_no_notebook(mode: str) -> None:
    state = AppStateBase(
        State({"session_manager": SimpleNamespace(mode=SessionMode(mode))})
    )
    assert state.notebook_for_session(FakeSession(None)) is None  # type: ignore[arg-type]


async def test_bridge_supplies_metadata_for_the_current_session(
    manager: FakeManager, tmp_path: Path
) -> None:
    prepare(manager, tmp_path, "a.py")
    session = FakeSession(str(tmp_path / "a.py"))
    manager.sessions["browser"] = session
    bridge = SessionBridge(
        manager,  # type: ignore[arg-type]
        request_metadata=lambda current: {
            "file": current.app_file_manager.path,
            "extra": 7,
        },
    )
    await bridge.open()
    notebook = bridge.notebook_for_session(session)  # type: ignore[arg-type]
    assert notebook is not None
    session.submitted.clear()
    run = notebook.run(
        "print(1)", request_id="metadata-test", request=None
    ).unwrap()
    await session.submitted.wait()
    assert session.commands[-1].request.meta == {
        "file": str(tmp_path / "a.py"),
        "extra": 7,
    }
    assert session.commands[-1].request.user == {}
    backend = bridge._backends[notebook.id]
    task = backend._runs[run.id].task
    assert task is not None
    session.broadcast(CompletedRunNotification(run_id=run.id))
    await task
    bridge.close()


async def test_deleting_notebook_removes_and_unbinds_config_store(
    manager: FakeManager, tmp_path: Path
) -> None:
    from marimo._session.notebook import AppFileManager

    prepare(manager, tmp_path, "a.py")
    path = tmp_path / "a.py"
    path.write_text(NOTEBOOK)
    bridge = SessionBridge(manager)  # type: ignore[arg-type]
    await bridge.open()
    try:
        record = bridge.index.notebook_for(str(path))
        assert record is not None
        await bridge.host.notebook(record.id)
        store = bridge._notebook_configs[record.id]
        store.bind(AppFileManager(path))
        await bridge.delete(record.id, request_id="delete")
        assert record.id not in bridge._notebook_configs
        assert store._file_manager is None
    finally:
        bridge.close()
