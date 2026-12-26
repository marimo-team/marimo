# Copyright 2026 Marimo. All rights reserved.
"""Graph work that must not grow with the size of the notebook."""

from __future__ import annotations

import ast
from itertools import pairwise
from typing import TYPE_CHECKING, Any

import pytest

from marimo._ast.cell import CellImpl, ImportWorkspace
from marimo._ast.compiler import compile_cell
from marimo._ast.sql_visitor import SQLRef
from marimo._ast.visitor import Name, VariableData
from marimo._runtime import dataflow
from marimo._runtime.dataflow import edges
from marimo._runtime.dataflow.topology import (
    GraphTopology,
    MutableGraphTopology,
)
from marimo._runtime.runner.cell_runner import Runner
from marimo._runtime.runner.hooks import NotebookCellHooks
from marimo._types.ids import CellId_t
from marimo._utils.inverted_index import InvertedIndex
from tests.performance import (
    LookupOnlyDict,
    assert_call_budget,
    assert_memory_budget,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Set as AbstractSet

    from marimo._runtime.dataflow.types import Edge

SIZES = [10, 500]


def build_graph(codes: list[str]) -> dataflow.DirectedGraph:
    graph = dataflow.DirectedGraph()
    for i, code in enumerate(codes):
        cell_id = CellId_t(str(i))
        graph.register_cell(cell_id, compile_cell(code, cell_id=cell_id))
    return graph


def star(size: int) -> dataflow.DirectedGraph:
    """Every cell references the first one."""
    return build_graph(
        ["import marimo as mo", *(f"y_{i} = mo" for i in range(1, size))]
    )


def chain(size: int) -> dataflow.DirectedGraph:
    """Every cell references the one before it."""
    return build_graph(
        ["x_0 = 0", *(f"x_{i} = x_{i - 1}" for i in range(1, size))]
    )


@pytest.mark.usefixtures("k")
async def test_cancelled_chain_walks_descendants_once() -> None:
    size = 240
    graph = build_graph(
        [
            "ready = True",
            "summary = ready",
            "x_0 = summary",
            *(f"x_{i} = summary + x_{i - 1}" for i in range(1, size)),
        ]
    )
    gate, middle, first = CellId_t("0"), CellId_t("1"), CellId_t("2")
    graph.cells[gate].set_run_result_status("exception", ValueError())
    graph.cells[middle].set_run_result_status("cancelled", cancelled_by=gate)
    runner = Runner(
        roots={first},
        graph=graph,
        glbls={},
        debugger=None,
        hooks=NotebookCellHooks(),
    )
    children = LookupOnlyDict(graph.children)
    graph.topology._children = children

    await runner.run_all()

    assert len(runner.cancelled_cells[gate]) == size
    assert children.lookups <= size


@pytest.mark.parametrize("size", SIZES)
def test_registering_a_cell_looks_up_only_its_relatives(size: int) -> None:
    graph = star(size)
    cells = LookupOnlyDict(graph.cells)
    graph.topology._cells = cells

    # References a name that every cell references, and deletes another
    graph.register_cell(
        CellId_t("new"), compile_cell("z = mo, y_1\ndel y_2", cell_id="new")
    )

    assert graph.parents["new"] == {"0", "1", "2"}
    assert cells.lookups <= 9


@pytest.mark.parametrize("size", SIZES)
def test_ancestor_checks_stop_at_first_match(size: int) -> None:
    graph = chain(size)
    cell_id, parent_id = CellId_t(str(size - 1)), CellId_t(str(size - 2))
    parent = graph.cells[parent_id]
    parent.set_stale(stale=True)
    parent.configure({"disabled": True})
    parent.set_run_result_status("exception")
    cells = LookupOnlyDict(graph.cells)
    parents = LookupOnlyDict(graph.parents)
    graph.topology._cells, graph.topology._parents = cells, parents

    assert graph.is_any_ancestor_stale(cell_id)
    assert graph.is_any_ancestor_disabled(cell_id)
    assert graph.is_any_ancestor_errored(cell_id)
    assert graph.is_disabled(cell_id)

    # Each check reads the cell's parents, then the parent
    assert parents.lookups <= 4
    assert cells.lookups <= 5


@pytest.mark.parametrize("disabled_parent", ["other", "499"])
def test_is_disabled_checks_both_parents_before_descending(
    disabled_parent: str,
) -> None:
    graph = chain(500)
    other, child = CellId_t("other"), CellId_t("child")
    graph.register_cell(other, compile_cell("y = 0", cell_id=other))
    graph.register_cell(child, compile_cell("x_499 + y", cell_id=child))
    graph.cells[CellId_t(disabled_parent)].configure({"disabled": True})
    cells = LookupOnlyDict(graph.cells)
    parents = LookupOnlyDict(graph.parents)
    graph.topology._cells, graph.topology._parents = cells, parents

    assert graph.is_disabled(child)
    assert cells.lookups <= 3
    assert parents.lookups <= 1


def test_ancestor_check_queues_each_cell_once() -> None:
    size = 200
    # A chain whose cells all share the same inputs, none of them stale
    inputs = [f"in_{i}" for i in range(size)]
    shared = ", ".join(inputs)
    graph = build_graph(
        [
            *(f"{name} = 0" for name in inputs),
            f"x_0 = {shared}",
            *(f"x_{i} = x_{i - 1}, {shared}" for i in range(1, size)),
        ]
    )
    last = CellId_t(str(2 * size - 1))
    assert len(graph.parents[last]) == size + 1

    with assert_memory_budget(200 * len(graph.cells)):
        assert not graph.is_any_ancestor_stale(last)


@pytest.mark.parametrize("size", SIZES)
def test_no_path_search_to_a_cell_without_parents(size: int) -> None:
    # Asked for when a cell is registered before the cells it depends on
    graph = chain(size)
    children = LookupOnlyDict(graph.children)
    graph.topology._children = children

    assert graph.get_path(CellId_t("1"), CellId_t("0")) == []
    assert children.lookups == 0


def test_path_search_memory_is_linear() -> None:
    size = 2000
    # A chain ending in a fan: every leaf is queued, a chain away from the
    # source, before the destination is found
    graph = MutableGraphTopology()
    ids = [CellId_t(str(i)) for i in range(size)]
    for cell_id in [*ids, CellId_t("dst")]:
        graph.add_node(cell_id, compile_cell("x = 1", cell_id=cell_id))
    half = size // 2
    for parent, child in pairwise(ids[:half]):
        graph.add_edge(parent, child)
    for leaf in ids[half:]:
        graph.add_edge(ids[half - 1], leaf)
    graph.add_edge(ids[-1], CellId_t("dst"))

    with assert_memory_budget(200 * size):
        path = graph.get_path(ids[0], CellId_t("dst"))

    assert len(path) == half + 1


def test_sorting_cells_does_not_search_a_list() -> None:
    class Unsearchable(list[CellId_t]):
        def __contains__(self, _item: object) -> bool:
            pytest.fail("Searched a list of cells; use a set")

    graph = chain(10)
    cell_ids = list(graph.cells)

    assert (
        dataflow.topological_sort(graph, Unsearchable(reversed(cell_ids)))
        == cell_ids
    )


class LookupOnlyInvertedIndex(
    LookupOnlyDict[Any, set[Any]], InvertedIndex[Any, Any]
):
    """InvertedIndex that fails if iterated instead of looked up by key."""


class MinimalTopology(GraphTopology):
    """Non-MutableGraphTopology wrapper to verify GraphTopology fallback."""

    def __init__(self, inner: MutableGraphTopology) -> None:
        self._inner = inner

    @property
    def cells(self) -> Mapping[CellId_t, CellImpl]:
        return self._inner.cells

    @property
    def children(self) -> Mapping[CellId_t, set[CellId_t]]:
        return self._inner.children

    @property
    def parents(self) -> Mapping[CellId_t, set[CellId_t]]:
        return self._inner.parents

    def referring_cells(self, name: Name) -> AbstractSet[CellId_t]:
        return self._inner.referring_cells(name)

    def deleting_cells(self, name: Name) -> AbstractSet[CellId_t]:
        return self._inner.deleting_cells(name)

    def get_path(self, source: CellId_t, dst: CellId_t) -> list[Edge]:
        return self._inner.get_path(source, dst)

    def ancestors(self, cell_id: CellId_t) -> set[CellId_t]:
        return self._inner.ancestors(cell_id)

    def descendants(self, cell_id: CellId_t) -> set[CellId_t]:
        return self._inner.descendants(cell_id)


def make_sql_cell(
    cell_id: str,
    variable_data: dict[Name, list[VariableData]],
    refs: set[Name],
    sql_refs: dict[Name, SQLRef],
) -> CellImpl:
    return CellImpl(
        key=hash(cell_id),
        code="",
        mod=ast.Module(body=[], type_ignores=[]),
        defs=set(variable_data.keys()),
        refs=set(refs),
        sql_refs=dict(sql_refs),
        temporaries=set(),
        variable_data=variable_data,
        deleted_refs=set(),
        language="sql",
        body=None,
        last_expr=None,
        cell_id=CellId_t(cell_id),
        import_workspace=ImportWorkspace(),
    )


def test_enabling_a_cell_walks_each_ancestor_once() -> None:
    size = 200
    midpoint = size // 2
    codes = ["x_0 = 0"]
    for idx in range(1, size):
        if idx == midpoint:
            codes.append(f"x_{idx} = x_{idx - 1} + side_gate")
        else:
            codes.append(f"x_{idx} = x_{idx - 1}")
    graph = build_graph(codes)
    side_id = CellId_t("side")
    graph.register_cell(
        side_id, compile_cell("side_gate = 1", cell_id=side_id)
    )
    for idx in range(30):
        extra_id = CellId_t(f"unrelated_{idx}")
        graph.register_cell(
            extra_id, compile_cell(f"u_{idx} = {idx}", cell_id=extra_id)
        )
    root_id = CellId_t("0")
    mid_before = CellId_t(str(midpoint - 1))
    mid_cell = CellId_t(str(midpoint))
    graph.cells[root_id].config.disabled = True
    graph.disable_cell(root_id)
    graph.cells[side_id].config.disabled = True
    graph.disable_cell(side_id)
    graph.cells[mid_before].set_stale(stale=True)
    graph.cells[mid_cell].set_stale(stale=True)
    graph.cells[root_id].config.disabled = False
    cells = LookupOnlyDict(graph.cells)
    parents = LookupOnlyDict(graph.parents)
    children = LookupOnlyDict(graph.children)
    graph.topology._cells = cells
    graph.topology._parents = parents
    graph.topology._children = children

    cells_to_run = graph.enable_cell(root_id)

    assert cells_to_run == {mid_before}
    assert not graph.cells[mid_before].disabled_transitively
    assert graph.cells[mid_cell].disabled_transitively
    assert parents.lookups <= size + 5, (
        f"Expected linear parent lookups during enable_cell, got {parents.lookups}"
    )


def test_reregistering_upstream_cell_avoids_per_child_path_search() -> None:
    size = 200
    codes = [
        "root = 1",
        "shared = root",
        "v_0 = shared",
        *(f"v_{idx} = shared + v_{idx - 1}" for idx in range(1, size)),
    ]
    graph = build_graph(codes)
    target_id = CellId_t("1")
    target_cell = graph.cells[target_id]
    graph.delete_cell(target_id)
    children = LookupOnlyDict(graph.children)
    graph.topology._children = children

    graph.register_cell(target_id, target_cell)

    assert len(graph.children[target_id]) == size
    assert not graph.cycles
    assert children.lookups <= 2 * size + 10, (
        f"Expected linear child lookups on upstream reregister, got {children.lookups}"
    )


def test_reregistering_cyclic_cell_detects_and_removes_cycles() -> None:
    graph = build_graph(["a = b", "b = c", "c = a + d", "d = c"])
    assert graph.cycles
    cell_c = graph.cells[CellId_t("2")]

    graph.delete_cell(CellId_t("2"))
    assert not graph.cycles
    graph.register_cell(CellId_t("2"), cell_c)

    assert len(graph.cycles) >= 2
    graph.cycle_tracker.remove_cycles_with_edge((CellId_t("0"), CellId_t("1")))
    graph.delete_cell(CellId_t("2"))
    assert not graph.cycles
    graph.cycle_tracker.remove_cycles_with_edge((CellId_t("0"), CellId_t("1")))
    assert (
        graph.cycle_tracker.get_cycles(list(graph.cells), graph.topology) == []
    )


def test_get_path_skips_dead_end_fan_with_bidirectional_search() -> None:
    graph = MutableGraphTopology()
    dummy = compile_cell("x = 1", cell_id=CellId_t("d"))
    for idx in range(500):
        graph.add_node(CellId_t(f"n{idx}"), dummy)
    for idx in range(50, 500):
        graph.add_edge(CellId_t("n0"), CellId_t(f"n{idx}"))
    for idx in range(20):
        graph.add_edge(CellId_t(f"n{idx}"), CellId_t(f"n{idx + 1}"))
    graph.add_node(CellId_t("iso_a"), dummy)
    graph.add_node(CellId_t("iso_b"), dummy)
    graph.add_edge(CellId_t("iso_a"), CellId_t("iso_b"))
    children = LookupOnlyDict(graph.children)
    parents = LookupOnlyDict(graph.parents)
    graph._children = children
    graph._parents = parents

    path = graph.get_path(CellId_t("n0"), CellId_t("n20"))
    unreachable_leaf = graph.get_path(CellId_t("n20"), CellId_t("n10"))
    unreachable_disjoint = graph.get_path(CellId_t("n0"), CellId_t("iso_b"))

    assert len(path) == 20
    assert path[0] == (CellId_t("n0"), CellId_t("n1"))
    assert path[-1] == (CellId_t("n19"), CellId_t("n20"))
    assert unreachable_leaf == []
    assert unreachable_disjoint == []
    assert children.lookups + parents.lookups <= 90, (
        f"Expected bidirectional get_path to skip dead-end fan, got {children.lookups + parents.lookups} lookups"
    )


def test_sql_dependency_resolution_uses_indexes_without_scanning() -> None:
    graph = build_graph([f"py_{idx} = {idx}" for idx in range(200)])
    cat_cell = make_sql_cell(
        "sql_cat",
        {"analytics": [VariableData(kind="catalog")]},
        set(),
        {},
    )
    cat_dup_cell = make_sql_cell(
        "sql_cat_dup",
        {"analytics": [VariableData(kind="catalog")]},
        set(),
        {},
    )
    schema_ref = SQLRef(table="", schema="core", catalog="analytics")
    schema_cell = make_sql_cell(
        "sql_schema",
        {"analytics.core": [VariableData(kind="schema", sql_ref=schema_ref)]},
        set(),
        {},
    )
    table_ref = SQLRef(table="orders", schema="core", catalog="analytics")
    table_cell = make_sql_cell(
        "sql_table",
        {"orders": [VariableData(kind="table", sql_ref=table_ref)]},
        set(),
        {},
    )
    view_ref = SQLRef(
        table="orders", schema="main", default_catalog="analytics"
    )
    view_cell = make_sql_cell(
        "sql_view",
        {
            "orders": [
                VariableData(kind="view", sql_ref=view_ref),
                VariableData(kind="view", sql_ref=view_ref),
            ]
        },
        {"analytics.orders"},
        {
            "analytics.orders": SQLRef(
                table="orders", schema="analytics", default_catalog="other"
            )
        },
    )
    query_ref = SQLRef(table="orders", schema="core", catalog="analytics")
    unqual_ref = SQLRef(table="orders")
    query_cell = make_sql_cell(
        "sql_query",
        {"df_out": [VariableData(kind="variable")]},
        {"analytics.core.orders", "orders", "py_0", "plain_sql_ref"},
        {"analytics.core.orders": query_ref, "orders": unqual_ref},
    )
    cells = LookupOnlyDict(graph.cells)
    typed_defs = LookupOnlyInvertedIndex(
        graph.definition_registry.typed_definitions
    )
    graph.topology._cells = cells
    graph.definition_registry.typed_definitions = typed_defs

    graph.register_cell(CellId_t("sql_schema"), schema_cell)
    graph.register_cell(CellId_t("sql_table"), table_cell)
    graph.register_cell(CellId_t("sql_view"), view_cell)
    graph.register_cell(CellId_t("sql_query"), query_cell)
    graph.register_cell(CellId_t("sql_cat"), cat_cell)
    graph.register_cell(CellId_t("sql_cat_dup"), cat_dup_cell)
    py_reader_id = CellId_t("py_reads_orders")
    graph.register_cell(
        py_reader_id, compile_cell("result = orders", cell_id=py_reader_id)
    )

    assert graph.definition_registry.sql_catalogs == frozenset({"analytics"})
    assert graph.definition_registry.sql_catalogs == frozenset({"analytics"})
    assert CellId_t("sql_schema") in graph.parents[CellId_t("sql_table")]
    assert CellId_t("sql_table") in graph.parents[CellId_t("sql_query")]
    assert CellId_t("sql_cat") in graph.parents[CellId_t("sql_query")]
    assert CellId_t("0") in graph.parents[CellId_t("sql_query")]
    assert graph.parents[py_reader_id] == set()
    assert graph.get_referring_cells("orders", language="sql") == {
        CellId_t("sql_view"),
        CellId_t("sql_query"),
    }
    assert graph.get_referring_cells("missing_tbl", language="sql") == set()
    assert graph.get_referring_cells("plain_sql_ref", language="sql") == {
        CellId_t("sql_query")
    }
    assert edges.get_referring_cells(
        "analytics.core",
        language="sql",
        topology=graph.topology,
        variable=VariableData(kind="schema"),
    ) == {CellId_t("sql_schema"), CellId_t("sql_table")}

    minimal = MinimalTopology(graph.topology)
    graph.topology._cells = dict(dict.items(cells))
    assert edges.get_referring_cells(
        "analytics.core",
        language="sql",
        topology=minimal,
        variable=VariableData(kind="schema"),
    ) == {CellId_t("sql_schema"), CellId_t("sql_table")}
    assert edges.get_referring_cells(
        "orders", language="sql", topology=minimal
    ) == {CellId_t("sql_view"), CellId_t("sql_query")}

    graph.delete_cell(py_reader_id)
    graph.delete_cell(CellId_t("sql_cat_dup"))
    assert graph.definition_registry.sql_catalogs == frozenset({"analytics"})
    graph.delete_cell(CellId_t("sql_cat"))
    assert graph.definition_registry.sql_catalogs == frozenset()
    graph.delete_cell(CellId_t("sql_query"))
    graph.delete_cell(CellId_t("sql_view"))
    graph.delete_cell(CellId_t("sql_table"))
    graph.delete_cell(CellId_t("sql_schema"))


def test_get_cycles_and_topological_sort_avoid_redundant_subgraph_work() -> (
    None
):
    class Unsearchable(list[CellId_t]):
        def __contains__(self, _item: object) -> bool:
            pytest.fail("Searched a list of cells; use a set")

    size = 200
    graph = chain(size)
    all_ids = list(graph.cells)
    children = LookupOnlyDict(graph.children)
    parents = LookupOnlyDict(graph.parents)
    graph.topology._children = children
    graph.topology._parents = parents

    cycles = dataflow.get_cycles(graph, all_ids)
    assert cycles == []
    assert children.lookups == 0
    assert parents.lookups == 0

    with assert_call_budget({dataflow.induced_subgraph: 0}):
        full_order = dataflow.topological_sort(graph, all_ids)
        subset_order = dataflow.topological_sort(
            graph, [CellId_t("10"), CellId_t("2"), CellId_t("5")]
        )
        single_order = dataflow.topological_sort(graph, [CellId_t("0")])
        empty_order = dataflow.topological_sort(graph, [])

    assert full_order == all_ids
    assert subset_order == [CellId_t("2"), CellId_t("5"), CellId_t("10")]
    assert single_order == [CellId_t("0")]
    assert empty_order == []
    assert children.lookups == size + 3
    assert parents.lookups == size + 4

    cyclic = build_graph(["x = y", "y = x", "z = 1"])
    assert (
        len(dataflow.get_cycles(cyclic, Unsearchable(list(cyclic.cells)))) == 1
    )
    assert len(dataflow.get_cycles(cyclic, set(cyclic.cells))) == 1
    assert dataflow.get_cycles(cyclic, [CellId_t("2")]) == []
    self_loop = MutableGraphTopology()
    self_loop.add_node(
        CellId_t("s"), compile_cell("a = 1", cell_id=CellId_t("s"))
    )
    self_loop.add_edge(CellId_t("s"), CellId_t("s"))
    assert dataflow.topological_sort(self_loop, [CellId_t("s")]) == []


def test_transitive_closure_and_register_ancestor_state_combinations() -> None:
    graph = build_graph(["a = 1", "b = a", "c = b", "d = c"])
    graph.cells[CellId_t("0")].set_stale(stale=True)
    graph.cells[CellId_t("1")].config.disabled = True

    graph.register_cell(
        CellId_t("e"), compile_cell("e = d", cell_id=CellId_t("e"))
    )

    assert graph.cells[CellId_t("e")].stale
    assert graph.cells[CellId_t("e")].disabled_transitively
    assert dataflow.transitive_closure(graph, set()) == set()
    assert dataflow.transitive_closure(
        graph,
        {CellId_t("0")},
        relatives=lambda cid, _ch: graph.children[cid],
    ) == {
        CellId_t("0"),
        CellId_t("1"),
        CellId_t("2"),
        CellId_t("3"),
        CellId_t("e"),
    }
    assert dataflow.transitive_closure(
        graph,
        {CellId_t("0")},
        relatives=lambda cid, _ch: graph.children[cid],
        predicate=lambda cell: not cell.config.disabled,
    ) == {CellId_t("0"), CellId_t("2"), CellId_t("3"), CellId_t("e")}

    priv_graph = build_graph(
        [
            "_secret = 1\ndef helper():\n    return _secret + other()",
            "def other():\n    return helper()",
        ]
    )
    assert priv_graph.get_transitive_references({"helper"}) == {
        "helper",
        "other",
        "_cell_0_secret",
    }
