# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import ast
import gc
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest

from marimo._ast import codegen, toplevel
from marimo._ast.cell import CellConfig
from marimo._ast.parse import parse_notebook
from marimo._ast.toplevel import TopLevelStatus
from marimo._ast.visitor import VariableData
from marimo._types.ids import CellId_t
from tests.utils import assert_call_counts

if TYPE_CHECKING:
    from collections.abc import Iterator
    from contextlib import AbstractContextManager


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
    class CountedVariables(dict[str, VariableData]):
        lookups = 0

        def get(self, key, default=None):
            self.lookups += 1
            return super().get(key, default)

        def items(self):
            pytest.fail("Serialization must not scan all notebook variables")

        def __iter__(self):
            pytest.fail("Serialization must not scan all notebook variables")

    variables = CountedVariables(
        {f"unrelated_{i}": VariableData() for i in range(size)}
    )
    variables["table"] = VariableData(kind="table")
    variables["x"] = VariableData()
    cell = toplevel.compile_cell("table = 1\nx = 2", CellId_t("sql"))
    serialized = codegen.to_functiondef(cell, "_", variable_data=variables)
    assert variables.lookups == len(cell.defs)
    assert "return (x,)" in serialized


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
    collections = 0

    def count(phase: str, info: dict[str, int]) -> None:
        nonlocal collections
        del info
        collections += phase == "start"

    threshold = gc.get_threshold()
    # A tiny threshold makes unpaused parsing collect about a thousand
    # times; paused, only the allocations around the pause can.
    gc.set_threshold(10)
    gc.callbacks.append(count)
    try:
        notebook = parse_notebook(contents)
    finally:
        gc.callbacks.remove(count)
        gc.set_threshold(*threshold)
    assert notebook is not None
    assert len(notebook.cells) == size
    assert collections <= 10
    assert gc.isenabled()
