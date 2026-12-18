# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import os
import runpy
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from marimo._ast.cell import CellConfig
from marimo._ast.type_inference import Inferred
from marimo._config.config_schema import MarimoConfig
from marimo._messaging.notebook.document import NotebookCell
from marimo._session.notebook import (
    AppFileManager,
    load_notebook,
    new_notebook,
    read_css_file,
)
from marimo._utils.http import HTTPException

if TYPE_CHECKING:
    from pathlib import Path

_NOTEBOOK_SOURCE = """
import marimo

app = marimo.App()


@app.cell
def __():
    x = 1
    return (x,)
"""


def _write_notebook(path: Path) -> Path:
    path.write_text(_NOTEBOOK_SOURCE)
    return path


def test_load_notebook_from_string_path(tmp_path: Path) -> None:
    nb = _write_notebook(tmp_path / "nb.py")
    fm = load_notebook(str(nb))
    assert isinstance(fm, AppFileManager)
    assert fm.path == str(nb.absolute())


def test_load_notebook_from_path_object(tmp_path: Path) -> None:
    nb = _write_notebook(tmp_path / "nb.py")
    fm = load_notebook(nb)
    assert fm.path == str(nb.absolute())


def test_load_notebook_resolves_relative_path(tmp_path: Path) -> None:
    nb = _write_notebook(tmp_path / "nb.py")
    original_cwd = os.getcwd()
    try:
        os.chdir(tmp_path)
        fm = load_notebook("nb.py")
    finally:
        os.chdir(original_cwd)
    assert fm.path == str(nb.absolute())


def test_load_notebook_rejects_non_notebook_extension(tmp_path: Path) -> None:
    bogus = tmp_path / "not_a_notebook.txt"
    bogus.write_text("hello")
    with pytest.raises(ValueError):
        load_notebook(bogus)


def test_load_notebook_loads_cells(tmp_path: Path) -> None:
    nb = _write_notebook(tmp_path / "nb.py")
    fm = load_notebook(nb)
    cells = list(fm.app.cell_manager.cell_data())
    assert len(cells) == 1
    assert "x = 1" in cells[0].code


def test_load_notebook_advances_document_version(tmp_path: Path) -> None:
    nb = _write_notebook(tmp_path / "nb.py")
    fm = load_notebook(nb)
    assert fm.app.cell_manager.document.version > 0


def test_new_notebook_returns_unbacked_manager() -> None:
    fm = new_notebook()
    assert isinstance(fm, AppFileManager)
    assert fm.path is None
    assert fm.filename is None


def test_new_notebook_advances_document_version() -> None:
    fm = new_notebook()
    assert fm.app.cell_manager.document.version > 0


def test_read_css_file_expands_home_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    css = "body { color: red; }"
    (tmp_path / "theme.css").write_text(css, encoding="utf-8")

    assert read_css_file("~/theme.css", filename=None) == css


def test_read_css_file_skips_unresolvable_home_directory() -> None:
    with patch(
        "pathlib.Path.expanduser",
        side_effect=RuntimeError("Could not determine home directory."),
    ):
        assert read_css_file("~/theme.css", filename=None) is None


@pytest.mark.parametrize("suffix", [".py", ".md"])
@pytest.mark.parametrize("first_writer", ["manifest", "cells"])
def test_manifest_and_cell_saves_preserve_each_other(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
    first_writer: str,
) -> None:
    from marimo._environments import script_metadata
    from marimo._session.notebook.serializer import get_notebook_serializer

    path = tmp_path / f"notebook{suffix}"
    serializer = get_notebook_serializer(path)
    notebook = get_notebook_serializer(tmp_path / "notebook.py").deserialize(
        script_metadata.dumps({"dependencies": []}) + "\n" + _NOTEBOOK_SOURCE
    )
    path.write_text(serializer.serialize(notebook))
    manager = load_notebook(path)
    previous = script_metadata.read_manifest(str(path))
    read = threading.Event()
    release = threading.Event()
    second_started = threading.Event()

    def pause_after_read(value):
        read.set()
        assert release.wait(timeout=5)
        return value

    if first_writer == "manifest":
        wrap_block = script_metadata.wrap_block
        monkeypatch.setattr(
            script_metadata,
            "wrap_block",
            lambda contents: pause_after_read(wrap_block(contents)),
        )
    else:
        serializer_type = type(serializer)
        extract_header = serializer_type.extract_header
        monkeypatch.setattr(
            serializer_type,
            "extract_header",
            lambda self, path: pause_after_read(extract_header(self, path)),
        )

    def save_manifest():
        return script_metadata.write_manifest(
            str(path), 'dependencies = ["requests"]\n', previous=previous
        )

    def save_cells():
        return manager.save_from_cells(
            [
                NotebookCell(
                    id=cell_id, code="x = 2", name="__", config=CellConfig()
                )
                for cell_id in manager.app.cell_manager.cell_ids()
            ]
        )

    first, second = (
        (save_manifest, save_cells)
        if first_writer == "manifest"
        else (save_cells, save_manifest)
    )

    def second_save():
        second_started.set()
        return second()

    # An in-flight environment operation can retain its carrier while saves
    # proceed; it must not own the notebook's read-modify-write lock.
    with (
        script_metadata.materialized_for_environment(str(path)),
        ThreadPoolExecutor(max_workers=2) as executor,
    ):
        first_task = executor.submit(first)
        try:
            assert read.wait(timeout=5)
            second_task = executor.submit(second_save)
            assert second_started.wait(timeout=5)
            # Give the second writer a chance to finish if saves don't
            # serialize; the final contents must preserve both edits either way.
            wait([second_task], timeout=0.1)
        finally:
            release.set()
        first_task.result(timeout=5)
        second_task.result(timeout=5)

    assert (
        script_metadata.read_manifest(str(path))
        == 'dependencies = ["requests"]\n'
    )
    saved = load_notebook(path)
    assert [cell.code for cell in saved.app.cell_manager.cell_data()] == [
        "x = 2"
    ]


_NOTEBOOK_WITH_PARAMETER = """
import marimo

app = marimo.App()


@app.cell
def _():
    x = 1
    return (x,)


@app.cell
def _(x):
    print(x)
    return
"""


class _ConfigReader:
    """Provide formatting configuration for save tests."""

    def __init__(self, infer_types: str) -> None:
        self.infer_types = infer_types

    def get_config(self, *, hide_secrets: bool = True) -> MarimoConfig:
        del hide_secrets
        return MarimoConfig.from_dict(
            {"formatting": {"infer_types": self.infer_types}}
        )


class _FakeBackend:
    """Infer `x` as `int` and record the module search path."""

    def __init__(self) -> None:
        self.search_paths: list[Path | None] = []

    def infer_definitions(
        self, source: str, names: set[str], search_path: Path | None
    ) -> dict[str, list[Inferred]]:
        del source, names
        self.search_paths.append(search_path)
        return {"x": [Inferred("builtins.int", "instance", "int")]}

    def resolve(
        self, source: str, expressions: list[str], search_path: Path | None
    ) -> list[Inferred | None]:
        del source, search_path
        return [None] * len(expressions)


def _cells_to_save(fm: AppFileManager) -> list[NotebookCell]:
    return [
        NotebookCell(
            id=data.cell_id, code=data.code, name=data.name, config=data.config
        )
        for data in fm.app.cell_manager.cell_data()
    ]


def test_infer_types_defaults_off_without_config(tmp_path: Path) -> None:
    fm = load_notebook(_write_notebook(tmp_path / "nb.py"))
    assert fm.config_reader is not None
    assert fm.infer_types == fm.notebook_config().formatting.infer_types


def test_infer_types_follows_live_config(tmp_path: Path) -> None:
    fm = load_notebook(_write_notebook(tmp_path / "nb.py"))
    reader = _ConfigReader(infer_types="off")
    fm.config_reader = reader  # type: ignore[assignment]
    assert fm.infer_types == "off"
    reader.infer_types = "jedi"
    assert fm.infer_types == "jedi"


def test_save_writes_inferred_types_to_disk_when_enabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb = tmp_path / "nb.py"
    nb.write_text(_NOTEBOOK_WITH_PARAMETER)
    fm = load_notebook(nb)
    fm.config_reader = _ConfigReader(infer_types="jedi")  # type: ignore[assignment]
    backend = _FakeBackend()
    monkeypatch.setattr(
        "marimo._ast.type_inference.JediBackend", lambda: backend
    )

    fm.save_from_cells(_cells_to_save(fm))

    assert "def _(x: int):" in nb.read_text()
    assert backend.search_paths == [tmp_path]


def test_save_normalizes_nonbreaking_spaces_with_inference(
    tmp_path: Path,
) -> None:
    nb = tmp_path / "nb.py"
    nb.write_text(_NOTEBOOK_WITH_PARAMETER)
    fm = load_notebook(nb)
    fm.config_reader = _ConfigReader(infer_types="jedi")  # type: ignore[assignment]
    cells = _cells_to_save(fm)
    cells[0] = NotebookCell(
        id=cells[0].id,
        code="x\u00a0=\u00a02",
        name=cells[0].name,
        config=cells[0].config,
    )

    fm.save_from_cells(cells)

    assert "def _(x: int):" in nb.read_text()
    _, values = runpy.run_path(str(nb))["app"].run()
    assert values["x"] == 2


def test_to_code_skips_type_inference_when_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nb = tmp_path / "nb.py"
    nb.write_text(_NOTEBOOK_WITH_PARAMETER)
    fm = load_notebook(nb)
    fm.config_reader = _ConfigReader(infer_types="off")  # type: ignore[assignment]

    def explode() -> None:
        raise AssertionError("the type inference backend must not run")

    monkeypatch.setattr("marimo._ast.type_inference.JediBackend", explode)
    assert "def _(x):" in fm.to_code()


def test_line_length_follows_config_and_defaults_to_79(tmp_path: Path) -> None:
    fm = load_notebook(_write_notebook(tmp_path / "nb.py"))
    assert fm.line_length == 79
    reader = _ConfigReader(infer_types="jedi")
    reader.get_config = lambda **_: MarimoConfig.from_dict(
        {"formatting": {"infer_types": "jedi", "line_length": 100}}
    )
    fm.config_reader = reader  # type: ignore[assignment]
    assert fm.line_length == 100


def test_on_persisted_reports_the_cells_and_config_written(
    tmp_path: Path,
) -> None:
    from marimo._messaging.notebook.document import NotebookCell
    from marimo._types.ids import CellId_t

    nb = tmp_path / "nb.py"
    nb.write_text(_NOTEBOOK_SOURCE.replace("App()", 'App(width="full")'))
    fm = AppFileManager(str(nb))
    seen: list[tuple[list[NotebookCell], dict[str, object]]] = []
    fm.on_persisted = lambda cells, config: seen.append((list(cells), config))
    (cell,) = fm.app.cell_manager.cell_data()
    cells = [NotebookCell(CellId_t(cell.cell_id), "x = 2", "_", CellConfig())]

    fm.save_from_cells(cells)

    assert seen == [(cells, {})]
    assert fm.notebook_config().display.notebook_width == "full"


def test_on_config_changed_fires_only_when_the_config_changes(
    tmp_path: Path,
) -> None:
    nb = tmp_path / "nb.py"
    nb.write_text(_NOTEBOOK_SOURCE)
    fm = AppFileManager(str(nb))
    changes: list[None] = []
    fm.on_config_changed = lambda: changes.append(None)

    fm.save_app_config({})
    assert changes == []

    fm.save_app_config({"width": "full"})
    assert len(changes) == 1

    fm.save_app_config({"width": "full"})
    assert len(changes) == 1


def test_save_layout_writes_the_sidecar_and_points_the_config_at_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "nb.py"
    path.write_text("import marimo\napp = marimo.App()\n")
    manager = AppFileManager(str(path))
    changes: list[None] = []
    manager.on_config_changed = lambda: changes.append(None)

    manager.save_layout({"type": "grid", "data": {"columns": 24, "cells": []}})

    assert manager.app.config.layout_file == "layouts/nb.grid.json"
    assert (tmp_path / "layouts" / "nb.grid.json").exists()
    assert len(changes) == 1

    manager.save_layout(None)

    assert manager.app.config.layout_file is None
    assert len(changes) == 2


def test_save_layout_needs_a_named_notebook() -> None:
    manager = AppFileManager(None)
    with pytest.raises(HTTPException):
        manager.save_layout({"type": "grid", "data": {}})
