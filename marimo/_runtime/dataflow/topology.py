# Copyright 2026 Marimo. All rights reserved.
"""Graph topology for cell dependencies.

This module provides the core graph structure for tracking cell relationships.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from marimo._core.errors import MarimoBugError
from marimo._runtime.dataflow.types import Edge
from marimo._utils.inverted_index import InvertedIndex

if TYPE_CHECKING:
    from collections.abc import Mapping, Set as AbstractSet

    from marimo._ast.cell import CellImpl
    from marimo._ast.visitor import Name
    from marimo._types.ids import CellId_t

_NO_CELLS: frozenset[CellId_t] = frozenset()


class GraphTopology(Protocol):
    """Graph topology protocol.

    This protocol is used to ensure that the graph topology is immutable. All mutations
    should go through the MutableGraphTopology class.
    """

    @property
    def cells(self) -> Mapping[CellId_t, CellImpl]: ...

    @property
    def children(self) -> Mapping[CellId_t, set[CellId_t]]: ...

    @property
    def parents(self) -> Mapping[CellId_t, set[CellId_t]]: ...

    def referring_cells(self, name: Name) -> AbstractSet[CellId_t]: ...

    def deleting_cells(self, name: Name) -> AbstractSet[CellId_t]: ...

    def get_path(self, source: CellId_t, dst: CellId_t) -> list[Edge]: ...

    def ancestors(self, cell_id: CellId_t) -> set[CellId_t]: ...

    def descendants(self, cell_id: CellId_t) -> set[CellId_t]: ...


@dataclass
class MutableGraphTopology(GraphTopology):
    """Pure graph structure: nodes and edges only.

    Responsibilities:
    - Store cells, parents, children mappings
    - Index cells by the names they reference and delete
    - Provide fast lookups and traversals
    - No business logic, just data structure
    """

    # Registration or removal can change variable declarations and uses.
    node_version: int = field(default=0, init=False, compare=False)

    # Nodes in the graph
    _cells: dict[CellId_t, CellImpl] = field(default_factory=dict)

    # Edge (u, v) means v is a child of u, i.e., v has a reference
    # to something defined in u
    _children: dict[CellId_t, set[CellId_t]] = field(default_factory=dict)

    # Reversed edges (parent pointers) for convenience
    _parents: dict[CellId_t, set[CellId_t]] = field(default_factory=dict)

    # Cells by the names they reference and delete, so that edges resolve
    # without scanning cells. A registered cell's refs must not change.
    _referring: InvertedIndex[Name, CellId_t] = field(
        default_factory=InvertedIndex
    )
    _deleting: InvertedIndex[Name, CellId_t] = field(
        default_factory=InvertedIndex
    )

    @property
    def cells(self) -> Mapping[CellId_t, CellImpl]:
        return self._cells

    @property
    def children(self) -> Mapping[CellId_t, set[CellId_t]]:
        return self._children

    @property
    def parents(self) -> Mapping[CellId_t, set[CellId_t]]:
        return self._parents

    def referring_cells(self, name: Name) -> AbstractSet[CellId_t]:
        """Get all cells that have a ref to `name`, as a live view."""
        return self._referring.get(name, _NO_CELLS)

    def deleting_cells(self, name: Name) -> AbstractSet[CellId_t]:
        """Get all cells that delete `name`, as a live view."""
        return self._deleting.get(name, _NO_CELLS)

    def ancestors(self, cell_id: CellId_t) -> set[CellId_t]:
        """Get all ancestors of a cell."""
        from marimo._runtime.dataflow import transitive_closure

        return transitive_closure(
            self, {cell_id}, children=False, inclusive=False
        )

    def descendants(self, cell_id: CellId_t) -> set[CellId_t]:
        """Get all descendants of a cell."""
        from marimo._runtime.dataflow import transitive_closure

        return transitive_closure(self, {cell_id}, inclusive=False)

    def add_node(self, cell_id: CellId_t, cell: CellImpl) -> None:
        """Add a cell to the graph topology."""
        if cell_id in self.cells:
            raise MarimoBugError(f"Cell {cell_id} is already in the graph")
        self.node_version += 1
        self._cells[cell_id] = cell
        self._children[cell_id] = set()
        self._parents[cell_id] = set()
        for name in cell.refs:
            self._referring.add(name, cell_id)
        for name in cell.deleted_refs:
            self._deleting.add(name, cell_id)

    def remove_node(self, cell_id: CellId_t) -> None:
        """Remove a cell from the graph topology.

        Also removes all edges connected to this cell.
        """
        if cell_id not in self.cells:
            raise ValueError(f"Cell {cell_id} not found")

        # Remove this node from its parents' children lists
        for parent_id in self._parents[cell_id]:
            self._children[parent_id].discard(cell_id)
        # Remove this node from its children's parent lists
        for child_id in self._children[cell_id]:
            self._parents[child_id].discard(cell_id)

        cell = self._cells[cell_id]
        for name in cell.refs:
            self._referring.discard(name, cell_id)
        for name in cell.deleted_refs:
            self._deleting.discard(name, cell_id)

        self.node_version += 1
        del self._cells[cell_id]
        del self._children[cell_id]
        del self._parents[cell_id]

    def reorder_nodes(self, ordered_ids: list[CellId_t]) -> None:
        """Reorder the internal cells dict to match the given id order.

        Ids not present in the graph are silently skipped.
        """
        self._cells = {
            cid: self._cells[cid] for cid in ordered_ids if cid in self._cells
        }

    def add_edge(self, parent: CellId_t, child: CellId_t) -> None:
        """Add an edge from parent to child."""
        self.children[parent].add(child)
        self.parents[child].add(parent)

    def remove_edge(self, parent: CellId_t, child: CellId_t) -> None:
        """Remove an edge from parent to child."""
        self.children[parent].discard(child)
        self.parents[child].discard(parent)

    def get_path(self, source: CellId_t, dst: CellId_t) -> list[Edge]:
        """Get a path from `source` to `dst`, if any.

        Returns an empty list if source == dst or if no path exists.
        """
        # Every path to `dst` ends with an edge from one of its parents.
        if source == dst or not self._parents.get(dst):
            return []

        # BFS recording how each node was reached, to build the path once.
        reached_from: dict[CellId_t, CellId_t] = {source: source}
        queue: deque[CellId_t] = deque([source])

        while queue:
            node = queue.popleft()
            for cid in self.children[node]:
                if cid in reached_from:
                    continue
                reached_from[cid] = node
                if cid == dst:
                    path: list[Edge] = []
                    while cid != source:
                        path.append((reached_from[cid], cid))
                        cid = reached_from[cid]
                    return path[::-1]
                queue.append(cid)
        return []
