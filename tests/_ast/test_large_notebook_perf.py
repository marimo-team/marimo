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
from marimo._types.ids import CellId_t
from tests.performance import (
    LookupOnlyDict,
    assert_gc_budget,
    assert_no_cell_compilation,
)
from tests.utils import assert_call_counts

if TYPE_CHECKING:
    from collections.abc import Iterator
    from contextlib import AbstractContextManager
    from pathlib import Path

_VALIDATE = "marimo._messaging.notebook.document._validate"


@pytest.fixture(autouse=True)
def isolated_caches() -> Iterator[None]:
    caches = (
        toplevel._compile_for_serialization,
        codegen._validate_serialized_cell,
    )
    for cache in caches:
        cache.cache_clear()
    try:
        yield
    finally:
        for cache in caches:
            cache.cache_clear()


def save_budget(count: int) -> AbstractContextManager[None]:
    return assert_call_counts(
        {
            "marimo._ast.toplevel.compile_cell": count,
            "marimo._ast.codegen.ast_parse": count,
        }
    )


@pytest.mark.parametrize("size", [10, 500])
def test_save_reuses_unchanged_cells(size: int) -> None:
    codes = [f"x_{i} = {i}" for i in range(size)]
    configs = [CellConfig() for _ in codes]
    names = ["_"] * size
    with save_budget(size):
        first = codegen.generate_filecontents(codes, names, configs)
    with save_budget(0):
        assert codegen.generate_filecontents(codes, names, configs) == first
    with save_budget(1):
        codes[size // 2] = f"x_{size // 2} = 999"
        changed = codegen.generate_filecontents(codes, names, configs)
    toplevel._compile_for_serialization.cache_clear()
    codegen._validate_serialized_cell.cache_clear()
    assert codegen.generate_filecontents(codes, names, configs) == changed


def test_cached_analysis_is_isolated() -> None:
    def status(cell_id: str = "a", disabled: bool = False) -> TopLevelStatus:
        return TopLevelStatus(
            CellId_t(cell_id),
            "_local = 1\nx = _local",
            "_",
            CellConfig(disabled=disabled),
            set(),
        )

    first = status(disabled=True)._cell
    assert first is not None
    first.defs.clear()
    first.refs.add("polluted")
    first.mod.body.clear()
    first.variable_data.clear()
    second = status()._cell
    assert second is not None
    assert second.defs == {"x"}
    assert "polluted" not in second.refs
    assert ast.dump(second.mod) == ast.dump(ast.parse(second.code))
    assert second.variable_data
    assert not second.config.disabled
    other = status("b")._cell
    assert other is not None
    assert second.temporaries != other.temporaries
    assert other.cell_id == "b"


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
    with assert_call_counts(
        {
            "marimo._ast.toplevel.compile_cell": 0,
            "marimo._ast.codegen.ast_parse": 1,
        }
    ):
        disabled = codegen.generate_filecontents(
            codes, names, [CellConfig(disabled=True)]
        )
    assert disabled != original
    with save_budget(0):
        assert (
            codegen.generate_filecontents(codes, names, [CellConfig()])
            == original
        )


def test_other_cell_changes_can_invalidate_serialized_output() -> None:
    codes = ["len = 1", "x = len([1])"]
    names = ["_", "_"]
    configs = [CellConfig(), CellConfig()]
    original = codegen.generate_filecontents(codes, names, configs)
    codes[0] = "other = 1"
    # Removing a shadowed builtin changes the second cell's signature too.
    with assert_call_counts(
        {
            "marimo._ast.toplevel.compile_cell": 1,
            "marimo._ast.codegen.ast_parse": 2,
        }
    ):
        changed = codegen.generate_filecontents(codes, names, configs)
    assert changed != original
    toplevel._compile_for_serialization.cache_clear()
    codegen._validate_serialized_cell.cache_clear()
    assert codegen.generate_filecontents(codes, names, configs) == changed


def test_save_deep_expression_matches_uncached_compilation() -> None:
    codes = ["x = " + "+".join(["1"] * 250)]
    names = ["_"]
    configs = [CellConfig()]
    with patch.object(
        toplevel, "_compile_for_serialization", toplevel.compile_cell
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
