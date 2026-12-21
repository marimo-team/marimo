# Copyright 2026 Marimo. All rights reserved.
"""Render the host's current document and retained results as static HTML."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, cast

from msgspec.structs import asdict

from marimo._ast.app_config import _AppConfig
from marimo._ast.cell import CellConfig
from marimo._ast.codegen import generate_filecontents
from marimo._client import protocol
from marimo._config.config import DEFAULT_CONFIG
from marimo._export.exporter import Exporter as Renderer
from marimo._export.requests import HTMLExportRequest
from marimo._export2 import ExportError, helpers
from marimo._schemas import session
from marimo._schemas.export_options import (
    HTMLExportOptions,
    NotebookExportSnapshot,
)
from marimo._schemas.notebook import NotebookCell, NotebookCellConfig
from marimo._utils.code import hash_code
from marimo._version import __version__

if TYPE_CHECKING:
    from marimo._client import NotebookClient
    from marimo._export2 import ExportWriter
    from marimo._messaging.mimetypes import KnownMimeType


def _outputs(cell: helpers.Cell) -> list[session.OutputType]:
    traceback = []
    match cell.outcome:
        case protocol.ExecutionFailedOutcome(error=error):
            name, message = error.name or error.kind, error.message
            if error.traceback:
                traceback.append(error.traceback.data)
        case protocol.ExecutionSkippedOutcome() as skipped:
            name, message = skipped.reason, skipped.message
        case protocol.CancelledOutcome():
            name, message = "interruption", "Interrupted"
        case _:
            if (media := cell.output) is None:
                return []
            return [{"type": "data", "data": {media.mimetype: media.data}}]
    return [
        session.ErrorOutput(
            type="error", ename=name, evalue=message, traceback=traceback
        )
    ]


def _console(content: protocol.ConsoleContent) -> session.ConsoleType:
    if isinstance(content, protocol.ConsoleText):
        return session.StreamOutput(
            type="stream",
            name=content.stream,
            text=content.text,
            mimetype="text/plain",
        )
    return session.StreamMediaOutput(
        type="streamMedia",
        name="media",
        data=content.media.data,
        mimetype=cast("KnownMimeType", content.media.mimetype),
    )


def _snapshot(notebook: helpers.Notebook) -> NotebookExportSnapshot:
    cells: list[NotebookCell] = []
    results: list[session.Cell] = []
    for cell in notebook.cells:
        source = cell.source
        digest = (
            hash_code(source.code)
            if source.code is not None
            else source.code_fingerprint
        )
        cells.append(
            NotebookCell(
                id=source.id,
                code=source.code,
                code_hash=digest,
                name=source.name,
                config=NotebookCellConfig(
                    column=source.config.column,
                    disabled=source.config.disabled,
                    hide_code=source.config.hide_code,
                    expand_output=source.config.expand_output,
                ),
            )
        )
        results.append(
            session.Cell(
                id=source.id,
                code_hash=digest,
                outputs=_outputs(cell),
                console=[_console(item.content) for item in cell.console],
            )
        )
    return NotebookExportSnapshot(
        notebook={
            "version": "1",
            "metadata": {"marimo_version": __version__},
            "cells": cells,
        },
        session={
            "version": session.VERSION,
            "metadata": {
                "marimo_version": __version__,
                "script_metadata_hash": None,
            },
            "cells": results,
        },
    )


@dataclass(frozen=True)
class HTMLExporter:
    include_code: bool = True
    project_root: Path | None = None

    async def __call__(
        self, client: NotebookClient, writer: ExportWriter
    ) -> None:
        notebook = await helpers.read_notebook(client)
        record = notebook.record
        filename = Path(record.name).name
        config = _AppConfig().update(notebook.document.app_config)
        if self.project_root is not None and record.path:
            filename = str(self.project_root / record.path)
        else:
            config.css_file = config.html_head_file = None

        code = ""
        if self.include_code:
            sources = [cell.source for cell in notebook.cells]
            codes = [s.code for s in sources if s.code is not None]
            if len(codes) != len(sources):
                raise ExportError(
                    "The host hid cell source. Use --no-include-code."
                )
            code = generate_filecontents(
                codes=codes,
                names=[s.name for s in sources],
                cell_configs=[CellConfig(**asdict(s.config)) for s in sources],
                config=config,
            )
        html, name = Renderer().export_as_html(
            HTMLExportRequest(
                filename=filename,
                app_code=code,
                app_config=config,
                snapshot=_snapshot(notebook),
                display_config=DEFAULT_CONFIG.display,
                options=HTMLExportOptions(
                    include_code=self.include_code, files=()
                ),
            )
        )
        writer.write_bytes(PurePosixPath(name), html.encode())
