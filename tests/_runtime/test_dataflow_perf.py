# Copyright 2026 Marimo. All rights reserved.
"""Graph work that must not grow with the size of the notebook."""

from __future__ import annotations

from itertools import pairwise

import pytest

from marimo._ast.compiler import compile_cell
from marimo._runtime import dataflow
from marimo._runtime.dataflow.topology import MutableGraphTopology
from marimo._runtime.runner.cell_runner import Runner
from marimo._runtime.runner.hooks import NotebookCellHooks
from marimo._types.ids import CellId_t
from tests.performance import (
    LookupOnlyDict,
    assert_memory_budget,
)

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
