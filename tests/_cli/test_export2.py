# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from contextlib import nullcontext
from typing import TYPE_CHECKING
from unittest.mock import Mock, patch

from click.testing import CliRunner
from msgspec.structs import replace

from marimo._cli.cli import main
from marimo._client import NotebookClient, protocol
from marimo._core.document import Document, DocumentCell
from marimo._core.stream import Stream
from tests._core.conftest import make_notebook, record, retained_execution
from tests._server.templates.utils import parse_mount_config

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path


def test_export_restored_results(tmp_path: Path) -> None:
    notebook = record()
    document = Document(
        [
            DocumentCell(protocol.CellId("edited"), "43"),
            DocumentCell(protocol.CellId("current"), "42"),
        ],
        {"app_title": "Example"},
    )
    source = make_notebook(notebook, Stream(), document=document)
    restored = retained_execution("current")

    async def events() -> AsyncIterator[protocol.Event]:
        yield protocol.events.record(notebook)
        yield protocol.events.record(restored.outputs[0])
        yield protocol.events.record(restored.execution)
        stale = replace(
            restored.execution,
            id=protocol.ExecutionId("old"),
            cell_id=protocol.CellId("edited"),
        )
        yield protocol.events.record(stale)
        for result in (restored.execution, stale):
            yield protocol.events.record(
                protocol.Output(
                    id=protocol.ItemId(f"{result.id}:output"),
                    execution_id=result.id,
                    media=protocol.Media(
                        mimetype="text/plain", data=result.id
                    ),
                )
            )
        for body, _ in reversed(list(source._records())):
            yield protocol.events.record(body)
        yield protocol.ReadyEvent(data={}, id="end")
        raise AssertionError("export read past ready")

    client = Mock(spec=NotebookClient)
    client.events.side_effect = lambda **_: nullcontext(events())
    output = tmp_path / "report.html"
    command = ["export2", "html", notebook.id]
    runner = CliRunner()
    with patch(
        "marimo._cli.export2._find_notebook", return_value=(client, tmp_path)
    ):
        result = runner.invoke(main, [*command, "-o", str(output)])
        assert result.exit_code == 0, result.exception
        config = parse_mount_config(output.read_text(encoding="utf-8"))
        assert config["appConfig"]["app_title"] == "Example"
        assert [cell["code"] for cell in config["notebook"]["cells"]] == [
            "43",
            "42",
        ]
        edited, current = config["session"]["cells"]
        assert edited["outputs"] == []
        assert current["outputs"] == [
            {"type": "data", "data": {"text/plain": "restored"}}
        ]
        assert current["console"][0]["text"] == "hello"

        hidden = runner.invoke(main, [*command, "--no-include-code"])
        assert hidden.exit_code == 0, hidden.exception
        redacted = parse_mount_config(hidden.output)
        assert all(not cell["code"] for cell in redacted["notebook"]["cells"])
        assert redacted["session"]["cells"][1] == {**current, "console": []}
