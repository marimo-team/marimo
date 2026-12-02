# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import ast
import gc
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from marimo._ast import codegen, load, toplevel
from marimo._ast.app import App, InternalApp
from marimo._ast.cell import CellConfig
from marimo._ast.parse import parse_notebook
from marimo._ast.toplevel import TopLevelStatus
from marimo._ast.visitor import VariableData
from marimo._messaging.notebook.document import NotebookCell
from marimo._session.notebook import AppFileManager
from marimo._types.ids import CellId_t
from tests.performance import (
    LookupOnlyDict,
    assert_call_budget,
    assert_gc_budget,
    assert_no_cell_compilation,
    isolated_caches,
)
from tests.utils import assert_call_counts

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from contextlib import AbstractContextManager
    from pathlib import Path

_VALIDATE = "marimo._messaging.notebook.document._validate"


@pytest.fixture(autouse=True)
def reset_save_caches() -> Iterator[Callable[[], None]]:
    with isolated_caches(
        toplevel._compile_for_serialization,
        codegen._validate_serialized_cell,
        codegen._format_markdown,
    ) as reset:
        yield reset


def save_budget(
    compiled: int, *, validated: int | None = None
) -> AbstractContextManager[None]:
    if validated is None:
        validated = compiled
    return assert_call_budget(
        {
            toplevel.compile_cell: compiled,
            toplevel.CellAnalysis.from_cell: compiled,
            codegen._validate_serialized_cell: validated,
            # The file writer can also parse the notebook header once.
            codegen.ast_parse: validated + 1,
        }
    )


@pytest.mark.parametrize("size", [10, 500])
def test_save_reuses_unchanged_cells(
    tmp_path: Path, size: int, reset_save_caches: Callable[[], None]
) -> None:
    path = tmp_path / "warm.py"
    cold_path = tmp_path / "cold.py"
    path.touch()
    cold_path.touch()
    warm = AppFileManager(str(path))
    cold = AppFileManager(str(cold_path))
    cells = [
        NotebookCell(
            id=CellId_t(str(i)),
            code=f"x_{i} = {i}",
            name="_",
            config=CellConfig(),
        )
        for i in range(size)
    ]
    cells[0].code = 'mo.md("hello")'
    with save_budget(size):
        warm.save_from_cells(cells)
    edits = ["# first edit", "# second edit"]
    snapshots = []
    # Comment-only edits need no AST walk, even for the edited cell.
    with (
        patch.object(
            ast.AST,
            "__deepcopy__",
            create=True,
            side_effect=AssertionError("Copied a cell AST during save"),
        ),
        assert_call_counts(
            {"ast.walk": 0, "marimo._ast.codegen.extract_markdown": 0}
        ),
    ):
        with save_budget(0):
            warm.save_from_cells(cells)
        for edit in edits:
            cells[-1].code = edit
            with save_budget(1):
                warm.save_from_cells(cells)
            snapshot = path.read_bytes()
            assert edit.encode() in snapshot
            snapshots.append(snapshot)

    for edit, expected in zip(edits, snapshots, strict=True):
        cells[-1].code = edit
        reset_save_caches()
        cold.save_from_cells(cells)
        assert cold_path.read_bytes() == expected


def test_cached_analysis_is_isolated() -> None:
    def status(cell_id: str = "a", disabled: bool = False) -> TopLevelStatus:
        return TopLevelStatus(
            CellId_t(cell_id),
            "_local = 1\nx = _local",
            "_",
            CellConfig(disabled=disabled),
            set(),
        )

    first = status(disabled=True)
    assert first.analysis is not None
    first.analysis.init_variable_data["x"].required_refs.clear()
    first.analysis.init_variable_data.clear()
    second = status()
    assert second.analysis is not None
    assert second.defs == {"x"}
    assert second.analysis.init_variable_data["x"].required_refs == {
        "_cell_a_local"
    }
    assert first.cell_config.disabled
    assert not second.cell_config.disabled
    other = status("b")
    assert other.analysis is not None
    assert other.analysis.init_variable_data["x"].required_refs == {
        "_cell_b_local"
    }


@pytest.mark.parametrize("size", [10, 500])
def test_sql_def_lookup_is_proportional_to_cell_defs(size: int) -> None:
    variables = LookupOnlyDict(
        {f"unrelated_{i}": VariableData() for i in range(size)}
    )
    variables["table"] = VariableData(kind="table")
    variables["x"] = VariableData()
    cell = toplevel.compile_cell("table = 1\nx = 2", CellId_t("sql"))
    serialized = codegen.to_functiondef(cell, "_", variable_data=variables)
    assert variables.lookups == len(cell.defs)
    assert "return (x,)" in serialized


@pytest.mark.parametrize("size", [10, 500])
def test_load_registers_cells_in_one_transaction(tmp_path, size: int) -> None:
    path = tmp_path / "notebook.py"
    path.write_text(
        "import marimo\napp = marimo.App()\n"
        + "".join(
            f"@app.cell\ndef _():\n    x_{i} = {i}\n" for i in range(size)
        )
        + "@app.cell\ndef _():\n    y = (\n",
        encoding="utf-8",
    )
    notebook = load.read_notebook(path)
    assert notebook is not None
    with assert_call_counts({_VALIDATE: 1}):
        app = load.load_notebook_ir(notebook)
    manager = app._cell_manager
    assert manager.document.version == 1
    assert list(manager.cell_ids()) == [
        c.id for c in load.source_cells(notebook)
    ]
    assert list(manager.codes())[-2:] == [
        f"x_{size - 1} = {size - 1}",
        "y = (",
    ]


def _write_notebook(tmp_path: Path, size: int) -> Path:
    path = tmp_path / "notebook.py"
    path.write_text(
        "import marimo\napp = marimo.App()\n"
        + "".join(
            f"@app.cell\ndef _():\n    x_{i} = {i}\n" for i in range(size)
        ),
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize("size", [10, 501])
def test_token_source_compiles_no_cells(tmp_path: Path, size: int) -> None:
    notebook = load.read_notebook(_write_notebook(tmp_path, size))
    assert notebook is not None
    with assert_no_cell_compilation():
        code = load.notebook_code(notebook)
    assert code == "".join(f"x_{i} = {i}" for i in range(size))


def _loaded_app(tmp_path: Path, size: int) -> App:
    notebook = load.read_notebook(_write_notebook(tmp_path, size))
    assert notebook is not None
    return load.load_notebook_ir(notebook)


@pytest.mark.parametrize("size", [10, 500])
def test_clone_registers_cells_in_one_transaction(
    tmp_path: Path, size: int
) -> None:
    app = _loaded_app(tmp_path, size)
    manager = app._cell_manager
    with (
        assert_call_counts({_VALIDATE: 1}),
        patch.object(
            manager, "get_cell_data", wraps=manager.get_cell_data
        ) as lookup,
    ):
        clone = app.clone()
    lookup.assert_not_called()
    assert list(clone._cell_manager.codes()) == list(manager.codes())


@pytest.mark.parametrize("size", [10, 500])
def test_apply_data_rebuilds_cells_in_one_transaction(
    tmp_path: Path, size: int
) -> None:
    internal_app = InternalApp(_loaded_app(tmp_path, size))
    manager = internal_app.cell_manager
    codes = list(manager.codes())
    codes[size // 2] = "y = 1"
    # One transaction builds the new cell list; one applies its diff.
    with assert_call_counts({_VALIDATE: 2}):
        internal_app.apply_data(
            cell_ids=list(manager.cell_ids()),
            codes=codes,
            names=list(manager.names()),
            configs=list(manager.configs()),
        )
    assert list(manager.codes()) == codes


@pytest.mark.parametrize(
    ("code", "valid"), [("x = 1", True), ("def broken(", False)]
)
def test_validation_result_is_cached(code: str, valid: bool) -> None:
    with assert_call_counts({"marimo._ast.codegen.ast_parse": 1}):
        for _ in range(2):
            assert codegen._validate_serialized_cell(code) is valid


def test_config_change_reuses_analysis_but_revalidates_output() -> None:
    codes, names = ["x = 1"], ["_"]
    original = codegen.generate_filecontents(codes, names, [CellConfig()])
    with save_budget(0, validated=1):
        disabled = codegen.generate_filecontents(
            codes, names, [CellConfig(disabled=True)]
        )
    assert disabled != original
    with save_budget(0):
        assert (
            codegen.generate_filecontents(codes, names, [CellConfig()])
            == original
        )


def test_other_cell_changes_can_invalidate_serialized_output(
    reset_save_caches: Callable[[], None],
) -> None:
    codes = ["len = 1", "x = len([1])"]
    names = ["_", "_"]
    configs = [CellConfig(), CellConfig()]
    original = codegen.generate_filecontents(codes, names, configs)
    codes[0] = "other = 1"
    # Removing a shadowed builtin changes the second cell's signature too.
    with save_budget(1, validated=2):
        changed = codegen.generate_filecontents(codes, names, configs)
    assert changed != original
    reset_save_caches()
    assert codegen.generate_filecontents(codes, names, configs) == changed


def test_save_deep_expression_matches_uncached_compilation() -> None:
    codes = ["x = " + "+".join(["1"] * 250)]
    names = ["_"]
    configs = [CellConfig()]
    with patch.object(
        toplevel,
        "_compile_for_serialization",
        lambda code, cell_id: toplevel.CellAnalysis.from_cell(
            toplevel.compile_cell(code, cell_id)
        ),
    ):
        expected = codegen.generate_filecontents(codes, names, configs)
    codegen._validate_serialized_cell.cache_clear()
    for _ in range(2):
        assert codegen.generate_filecontents(codes, names, configs) == expected


def test_save_ignores_metadata_on_shared_ast_nodes(monkeypatch) -> None:
    class ForeignTree:
        def __deepcopy__(self, memo):
            del memo
            pytest.fail("Copied an unrelated tree through AST metadata")

    codes = ["x = -a + b and c < d"]
    names = ["_"]
    configs = [CellConfig()]
    expected = codegen.generate_filecontents(codes, names, configs)
    # Traceback tools attach parent links even to process-wide AST singletons.
    for node in ast.walk(ast.parse(codes[0])):
        if isinstance(
            node,
            (
                ast.expr_context,
                ast.operator,
                ast.unaryop,
                ast.boolop,
                ast.cmpop,
            ),
        ):
            monkeypatch.setattr(node, "parent", ForeignTree(), raising=False)
    with save_budget(0):
        assert codegen.generate_filecontents(codes, names, configs) == expected
    toplevel._compile_for_serialization.cache_clear()
    with assert_call_counts({"marimo._ast.toplevel.compile_cell": 1}):
        assert codegen.generate_filecontents(codes, names, configs) == expected


def test_parse_notebook_pauses_gc() -> None:
    size = 500
    contents = codegen.generate_filecontents(
        [f"x_{i} = [{i}]" for i in range(size)],
        ["_"] * size,
        [CellConfig() for _ in range(size)],
    )
    with assert_gc_budget(10):
        notebook = parse_notebook(contents)
    assert notebook is not None
    assert len(notebook.cells) == size
    assert gc.isenabled()
