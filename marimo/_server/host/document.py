# Copyright 2026 Marimo. All rights reserved.
"""Translate between host records and the editor's document model.

The host owns protocol edits and etags. Sessions still own the editor's
transaction history, so the bridge mirrors each session transaction into
the host document.

While a session is attached it also owns the title and layout options,
and the host document only mirrors them. Host edits change cells and their order.

TODO: An editor title or layout change produces no document transaction, so
the host does not learn of it until the next cell transaction, and
`app_config` and `app_config_etag` on the host stream lag until then.
Nothing writes these options from the host side, so no data is at risk.
Resolve once the frontend consumes the host protocol, when a config
change becomes a change on the core document like any other.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from marimo._ast import load
from marimo._ast.cell import CellConfig
from marimo._ast.cell_id import notebook_cell_ids
from marimo._ast.names import DEFAULT_CELL_NAME
from marimo._config.deprecations import notebook_document_options
from marimo._core import protocol
from marimo._core.document import DocumentCell
from marimo._messaging.notebook import (
    CreateCell,
    DeleteCell,
    DocumentChange,
    NotebookCell,
    ReorderCells,
    SetCode,
    SetConfig,
    SetName,
    Transaction,
)
from marimo._messaging.notification import (
    NotebookDocumentTransactionNotification,
)
from marimo._runtime.commands import EditCellsCommand
from marimo._session.notebook.file_manager import app_config
from marimo._types.ids import CellId_t

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from marimo._core.document import Document
    from marimo._messaging.notebook import NotebookDocument
    from marimo._runtime.commands import CommandMessage
    from marimo._session.notebook import AppFileManager
    from marimo._session.session import Session


def notebook_options(manager: AppFileManager) -> dict[str, Any]:
    """Project title and layout options into the editor document."""
    return notebook_document_options(manager.app.config.asdict_difference())


def from_session(
    session: Session,
) -> tuple[list[DocumentCell], dict[str, Any]]:
    return (
        sources(session.document.cells),
        notebook_options(session.app_file_manager),
    )


def sources(cells: Iterable[NotebookCell]) -> list[DocumentCell]:
    """The document sources for the editor's cells."""
    return [
        DocumentCell(
            protocol.CellId(cell.id),
            cell.code,
            cell.name,
            _config(cell.config),
        )
        for cell in cells
    ]


def from_file_manager(
    manager: AppFileManager,
) -> tuple[list[DocumentCell], dict[str, Any]]:
    cells = [
        DocumentCell(
            protocol.CellId(data.cell_id),
            data.code,
            data.name,
            _config(data.config),
        )
        for data in manager.app.cell_manager.cell_data()
    ]
    return cells, notebook_options(manager)


def from_file(path: str) -> tuple[list[DocumentCell], dict[str, Any]]:
    """Read a notebook file's cells and document options without compiling a cell.

    The cells have the ids a session loading the same file gives them.

    Raises what `marimo._ast.load.read_notebook` raises.
    """
    notebook = load.read_notebook(path)
    config = app_config(notebook)
    cells = [] if notebook is None else sources(load.source_cells(notebook))
    if not cells:
        cells = [
            DocumentCell(
                protocol.CellId(notebook_cell_ids().create_cell_id()),
                "",
                DEFAULT_CELL_NAME,
                _config(CellConfig()),
            )
        ]
    return cells, notebook_document_options(config.asdict_difference())


def _config(config: CellConfig) -> protocol.CellConfig:
    return protocol.CellConfig(
        column=config.column,
        disabled=config.disabled,
        hide_code=config.hide_code,
        expand_output=config.expand_output,
    )


def _cell_config(config: protocol.CellConfig) -> CellConfig:
    return CellConfig(
        column=config.column,
        disabled=config.disabled,
        hide_code=config.hide_code,
        expand_output=config.expand_output,
    )


def to_notebook_cell(cell: DocumentCell) -> NotebookCell:
    return NotebookCell(
        id=CellId_t(cell.id),
        code=cell.code,
        name=cell.name,
        config=_cell_config(cell.config),
    )


def apply_to_session(
    session: Session,
    document: Document,
    put: Callable[[CommandMessage], None] | None = None,
) -> None:
    """Apply the document's cells and order to the session as one transaction.

    The session tells its consumers, so the frontend sees the edit and
    the host backend mirrors it back as a no-op. The kernel is told of
    the edit as one command. Deletions and configs take effect before
    any run the edit causes, so a cell the edit deletes or disables does
    not run when a cell it depended on goes. Code reaches the kernel for
    cells that have never run, so their first run uses it. A cell that
    has run keeps its code until its next run, and enabling it runs that
    code. The app config is the session's own and is left alone.
    """
    transaction, command = apply_to_document(session.document, document)
    if transaction is None:
        return
    session.notify(
        NotebookDocumentTransactionNotification(transaction=transaction),
        from_consumer_id=None,
    )
    if command is None:
        return
    if put is not None:
        # The backend keeps the edit in turn with runs it is still preparing.
        put(command)
    else:
        session.put_control_request(command, from_consumer_id=None)


def apply_to_document(
    current: NotebookDocument, document: Document
) -> tuple[Transaction | None, EditCellsCommand | None]:
    """Apply host cells to the editor document and return the kernel update."""
    changes: list[DocumentChange] = []
    codes: dict[CellId_t, str] = {}
    configs: dict[CellId_t, dict[str, Any]] = {}
    previous: CellId_t | None = None
    # Reversed so the first cell with an id wins, as in `NotebookDocument.get`.
    by_id = {cell.id: cell for cell in reversed(current.cells)}
    for cell in document:
        cell_id = CellId_t(cell.id)
        existing = by_id.get(cell_id)
        config = _cell_config(cell.config)
        if existing is None:
            changes.append(
                CreateCell(
                    cell_id=cell_id,
                    code=cell.code,
                    name=cell.name,
                    config=config,
                    after=previous,
                )
            )
            codes[cell_id] = cell.code
            if config != CellConfig():
                configs[cell_id] = config.asdict()
        else:
            if existing.code != cell.code:
                changes.append(SetCode(cell_id=cell_id, code=cell.code))
                codes[cell_id] = cell.code
            if existing.name != cell.name:
                changes.append(SetName(cell_id=cell_id, name=cell.name))
            if _config(existing.config) != cell.config:
                changes.append(
                    SetConfig(
                        cell_id=cell_id,
                        column=cell.config.column,
                        disabled=cell.config.disabled,
                        hide_code=cell.config.hide_code,
                        expand_output=cell.config.expand_output,
                    )
                )
                configs[cell_id] = config.asdict()
        previous = cell_id
    wanted = {CellId_t(cell.id) for cell in document}
    deleted = [c for c in current.cell_ids if c not in wanted]
    changes.extend(DeleteCell(cell_id=cell_id) for cell_id in deleted)
    order = [CellId_t(c.id) for c in document]
    if current.cell_ids != order:
        changes.append(ReorderCells(cell_ids=tuple(order)))
    if not changes:
        return None, None
    applied = current.apply(Transaction(changes=tuple(changes), source="host"))
    command = (
        EditCellsCommand(codes=codes, configs=configs, delete_ids=deleted)
        if codes or configs or deleted
        else None
    )
    return applied, command
