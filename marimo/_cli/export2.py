# Copyright 2026 Marimo. All rights reserved.
"""Experimental CLI for exporting the state a local host already has."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import click

from marimo._cli.help_formatter import ColoredGroup
from marimo._cli.utils import prompt_to_overwrite
from marimo._client import ClientError, HostClient, discover_hosts, protocol
from marimo._export2 import ExportError
from marimo._export2.helpers import read_snapshot
from marimo._export2.html import HTMLExporter

if TYPE_CHECKING:
    from pathlib import PurePosixPath

    from marimo._client import NotebookClient


@dataclass
class _FileWriter:
    output: Path | None

    def write_bytes(self, _name: PurePosixPath, data: bytes, /) -> None:
        if self.output is None:
            click.echo(data, nl=False)
        else:
            self.output.parent.mkdir(parents=True, exist_ok=True)
            self.output.write_bytes(data)


async def _find_notebook(
    notebook_id: str,
) -> tuple[NotebookClient, Path | None]:
    matches = []
    for record in discover_hosts():
        host = HostClient.connect(record.url, token=record.token)
        catalog = await read_snapshot(host, ["project", "notebook"])
        roots = {
            p.id: Path(p.root)
            for p in catalog
            if isinstance(p, protocol.Project) and p.root
        }
        for item in catalog:
            if isinstance(item, protocol.Notebook) and item.id == notebook_id:
                matches.append(
                    (host.notebook(item), roots.get(item.project_id))
                )
    if not matches:
        raise ExportError(
            f"No local notebook matches {notebook_id!r}. Try 'marimo pair list'."
        )
    if len(matches) > 1:
        raise ExportError(f"Multiple hosts serve notebook {notebook_id!r}.")
    return matches[0]


@click.group(cls=ColoredGroup, hidden=True)
def export2() -> None:
    """Export a notebook from a local marimo host."""


@export2.command()
@click.argument("notebook_id")
@click.option(
    "-o",
    "--output",
    type=click.Path(path_type=Path, dir_okay=False),
    help="Write HTML to this file. Defaults to stdout.",
)
@click.option(
    "--include-code/--no-include-code",
    default=True,
    help="Include notebook code and console output.",
)
def html(notebook_id: str, output: Path | None, include_code: bool) -> None:
    """Export current results without running cells.

    Find notebook IDs with `marimo pair list`. Widget models and virtual
    files are unavailable through the host protocol.
    """
    if output and not prompt_to_overwrite(output):
        return

    async def run() -> None:
        client, root = await _find_notebook(notebook_id)
        exporter = HTMLExporter(include_code=include_code, project_root=root)
        await exporter(client, _FileWriter(output))

    try:
        asyncio.run(run())
    except (ClientError, ExportError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
