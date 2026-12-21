# Copyright 2026 Marimo. All rights reserved.
"""Read a notebook once, in display order, without starting a runtime."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from marimo._client import protocol
from marimo._export2 import ExportError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from marimo._client import HostClient, NotebookClient


@dataclass(frozen=True)
class Cell:
    source: protocol.Cell
    outcome: protocol.ExecutionOutcome | None = None
    output: protocol.Media | None = None
    console: tuple[protocol.Console, ...] = ()


@dataclass(frozen=True)
class Notebook:
    record: protocol.Notebook
    document: protocol.Document
    cells: tuple[Cell, ...]


async def read_snapshot(
    client: HostClient | NotebookClient, kinds: Sequence[protocol.ObjectKind]
) -> list[protocol.events.Body]:
    """Read through ready, discarding any interrupted snapshot."""
    records: list[protocol.events.Body] = []
    async with client.events(kinds=kinds) as events:
        async for event in events:
            if isinstance(event, protocol.ReadyEvent):
                return records
            if isinstance(event, protocol.ResetEvent):
                records.clear()
            elif isinstance(event, protocol.events.RecordEvent):
                records.append(event.record)
    raise ExportError("The host disconnected before the snapshot was ready.")


async def read_notebook(client: NotebookClient) -> Notebook:
    """Join each cell to its last completed result for the current source."""
    records = await read_snapshot(
        client,
        ["notebook", "document", "cell", "execution", "output", "console"],
    )
    notebook = None
    document = None
    cells: dict[protocol.CellId, Cell] = {}
    outputs: dict[protocol.ExecutionId, protocol.Media | None] = {}
    console: dict[protocol.ExecutionId, list[protocol.Console]] = defaultdict(
        list
    )
    for record in records:
        match record:
            case protocol.Notebook():
                notebook = record
            case protocol.Document():
                document = record
            case protocol.Cell():
                cells[record.id] = Cell(record)
            case protocol.Output():
                outputs[record.execution_id] = record.media
            case protocol.Console():
                console[record.execution_id].append(record)

    if notebook is None or document is None:
        raise ExportError("The host returned an incomplete notebook.")

    # Outputs and cells can arrive on either side of their execution.
    for result in records:
        if (
            not isinstance(result, protocol.Execution)
            or result.cell_id is None
        ):
            continue
        if not isinstance(result.state, protocol.ExecutionCompleted):
            continue
        source = cells[result.cell_id].source
        if result.code_fingerprint == source.code_fingerprint:
            cells[source.id] = Cell(
                source,
                result.state.outcome,
                outputs.get(result.id),
                tuple(sorted(console[result.id], key=lambda item: item.seq)),
            )
    return Notebook(
        notebook, document, tuple(cells[cid] for cid in document.order)
    )
