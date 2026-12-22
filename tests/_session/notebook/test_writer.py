# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from marimo._ast.cell import CellConfig
from marimo._config.settings import GLOBAL_SETTINGS
from marimo._environments import script_metadata
from marimo._messaging.notebook.document import NotebookCell
from marimo._session.notebook.storage import FilesystemStorage
from marimo._session.notebook.writer import NotebookWriter, cells_to_ir
from marimo._types.ids import CellId_t

if TYPE_CHECKING:
    from pathlib import Path

HEADER = """# /// script
# dependencies = ["requests"]
# ///
"""

NOTEBOOK = (
    HEADER
    + """
import marimo

app = marimo.App()


@app.cell
def _():
    x = 1
    return (x,)
"""
)


class CountingStorage(FilesystemStorage):
    def __init__(self) -> None:
        super().__init__()
        self.writes = 0
        self.fail = False

    def write(self, path: Path, content: str) -> None:
        if self.fail:
            raise OSError("disk full")
        self.writes += 1
        super().write(path, content)


def cells(code: str, name: str = "_") -> list[NotebookCell]:
    return [NotebookCell(CellId_t("c"), code, name, CellConfig())]


def test_cells_to_ir_names_unnamed_cells() -> None:
    ir = cells_to_ir(cells("x = 1", name=""), {"width": "full"})

    assert [cell.name for cell in ir.cells] == ["_"]
    assert ir.app.options == {"width": "full"}
    assert ir.header is None


def test_write_keeps_the_header(tmp_path: Path) -> None:
    path = tmp_path / "nb.py"
    path.write_text(NOTEBOOK)
    writer = NotebookWriter()

    text = writer.write_ir(
        path, notebook=cells_to_ir(cells("x = 2"), {}), persist=True
    )

    assert text.startswith(HEADER)
    assert path.read_text() == text
    assert "x = 2" in text


def test_write_reads_the_header_from_the_previous_path(tmp_path: Path) -> None:
    old = tmp_path / "old.py"
    old.write_text(NOTEBOOK)
    new = tmp_path / "new.py"
    writer = NotebookWriter()

    text = writer.write_ir(
        new,
        notebook=cells_to_ir(cells("x = 1"), {}),
        persist=True,
        previous_path=old,
    )

    assert text.startswith(HEADER)


def test_unchanged_content_is_not_written_again(tmp_path: Path) -> None:
    path = tmp_path / "nb.py"
    path.write_text(NOTEBOOK)
    storage = CountingStorage()
    writer = NotebookWriter(storage)
    notebook = cells_to_ir(cells("x = 2"), {})

    first = writer.write_ir(path, notebook=notebook, persist=True)
    second = writer.write_ir(path, notebook=notebook, persist=True)

    assert storage.writes == 1
    assert first.strip() == second.strip()


def test_serializing_without_persisting_leaves_the_file_alone(
    tmp_path: Path,
) -> None:
    path = tmp_path / "nb.py"
    path.write_text(NOTEBOOK)
    writer = NotebookWriter()

    text = writer.write_ir(
        path, notebook=cells_to_ir(cells("x = 2"), {}), persist=False
    )

    assert "x = 2" in text
    assert path.read_text() == NOTEBOOK
    assert writer.last_content is None


def test_failed_write_keeps_the_baseline(tmp_path: Path) -> None:
    path = tmp_path / "nb.py"
    path.write_text(NOTEBOOK)
    storage = CountingStorage()
    writer = NotebookWriter(storage)
    written = writer.write_ir(
        path, notebook=cells_to_ir(cells("x = 2"), {}), persist=True
    )

    storage.fail = True
    with pytest.raises(OSError):
        writer.write_ir(
            path, notebook=cells_to_ir(cells("x = 3"), {}), persist=True
        )

    assert writer.content_matches_last_save(written)
    assert path.read_text() == written


def test_content_matches_ignores_the_generated_with_version(
    tmp_path: Path,
) -> None:
    path = tmp_path / "nb.py"
    path.write_text(NOTEBOOK)
    writer = NotebookWriter()
    written = writer.write_ir(
        path, notebook=cells_to_ir(cells("x = 2"), {}), persist=True
    )
    (line,) = [
        line
        for line in written.splitlines()
        if line.startswith("__generated_with")
    ]

    assert writer.content_matches_last_save(
        written.replace(line, '__generated_with = "0.0.0"')
    )
    assert not writer.content_matches_last_save(
        written.replace("x = 2", "x = 3")
    )


@pytest.mark.parametrize(
    "header",
    [
        "# Keep this comment\n",
        '#!/usr/bin/env python\n# /// marimo\n# [display]\n# notebook_width = "full"\n# ///\n',
    ],
)
def test_sandbox_save_preserves_header_without_script_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, header: str
) -> None:
    monkeypatch.setattr(GLOBAL_SETTINGS, "MANAGE_SCRIPT_METADATA", True)
    path = tmp_path / "notebook.py"
    text = NotebookWriter().write_ir(
        path,
        notebook=cells_to_ir(cells("x = 1"), {}, header=header),
        persist=True,
    )
    if header.startswith("#!"):
        shebang, _, header = header.partition("\n")
        assert text.startswith(shebang + "\n")
    assert header.strip() in text
    assert script_metadata.loads(text)["dependencies"] == ["marimo"]
    assert script_metadata.loads(text, block_type="marimo") == (
        script_metadata.loads(header, block_type="marimo")
    )


@pytest.mark.parametrize(
    "manifest",
    [{}, {"dependencies": ["requests>=2"], "requires-python": ">=3.10"}],
)
def test_sandbox_save_preserves_existing_script_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    manifest: dict[str, object],
) -> None:
    monkeypatch.setattr(GLOBAL_SETTINGS, "MANAGE_SCRIPT_METADATA", True)
    block = script_metadata.dumps(manifest)
    header = (
        '# /// marimo\n# [display]\n# notebook_width = "full"\n# ///\n\n'
        + block
        + "\n"
    )
    path = tmp_path / "notebook.py"
    text = NotebookWriter().write_ir(
        path,
        notebook=cells_to_ir(cells("x = 1"), {}, header=header),
        persist=True,
    )
    assert text.startswith(header)
    assert text.count("# /// script") == 1
    assert script_metadata.loads(text) == manifest


@pytest.mark.parametrize("dependencies", [None, ["requests>=2"]])
def test_sandbox_python_save_preserves_markdown_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dependencies: list[str] | None,
) -> None:
    from marimo._utils import yaml

    monkeypatch.setattr(GLOBAL_SETTINGS, "MANAGE_SCRIPT_METADATA", True)
    frontmatter = {
        "header": script_metadata.wrap_block(
            '[display]\nnotebook_width = "full"', block_type="marimo"
        ),
    }
    if dependencies is not None:
        frontmatter["pyproject"] = (
            'dependencies = ["requests>=2"] # Keep this comment\n'
        )
    text = NotebookWriter().write_ir(
        tmp_path / "notebook.py",
        notebook=cells_to_ir(
            cells("x = 1"), {}, header=yaml.dump(frontmatter)
        ),
        persist=True,
    )
    assert script_metadata.loads(text)["dependencies"] == (
        ["marimo"] if dependencies is None else dependencies
    )
    assert script_metadata.loads(text, block_type="marimo") == {
        "display": {"notebook_width": "full"}
    }
    if dependencies is not None:
        assert "# Keep this comment" in text
