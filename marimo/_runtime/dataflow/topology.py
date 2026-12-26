# Copyright 2026 Marimo. All rights reserved.
"""Graph topology for cell dependencies.

This module provides the core graph structure for tracking cell relationships.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from marimo._runtime.dataflow.types import Edge
from marimo._utils.inverted_index import InvertedIndex

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Set as AbstractSet

    from marimo._ast.cell import CellImpl
    from marimo._ast.visitor import Name, VariableData
    from marimo._types.ids import CellId_t

_NO_CELLS: frozenset[CellId_t] = frozenset()


def binding_definitions(data: list[VariableData]) -> Iterable[VariableData]:
    """Keep the last definition of each binding sharing this leaf name."""
    if len(data) == 1 or data[-1].sql_ref is None:
        return (data[-1],)
    return {v.sql_ref: v for v in data if v.sql_ref is not None}.values()


def target_schemas(cell: CellImpl) -> set[Name]:
    """Schemas required before the cell can create its tables and views."""
    return {
        schema
        for data in cell.variable_data.values()
        for variable in binding_definitions(data)
        if variable.sql_ref is not None
        and (schema := variable.sql_ref.qualified_schema) is not None
    }


def _sql_ref_index_keys(cell: CellImpl) -> set[str]:
    keys: set[str] = set()
    sql_refs = cell.sql_refs
    for ref in cell.refs:
        keys.add(ref.lower())
        sql_ref = sql_refs.get(ref)
        if sql_ref is not None:
            keys.add(sql_ref.table.lower())
            keys.update(
                catalog_key.lower() for catalog_key in sql_ref.catalog_keys
            )
            keys.update(part.lower() for part in sql_ref.parts)
    return keys


def _sql_catalog_aliases(cell: CellImpl) -> set[str]:
    aliases: set[str] = set()
    for sql_ref in cell.sql_refs.values():
        if (alias := sql_ref.catalog_alias) is not None:
            aliases.add(alias)
    for data in cell.variable_data.values():
        for var in data:
            if (
                var.sql_ref is not None
                and (alias := var.sql_ref.catalog_alias) is not None
            ):
                aliases.add(alias)
    return aliases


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

    # SQL-only lookup indexes so SQL dependency resolution avoids scanning all cells.
    _sql_referring: InvertedIndex[str, CellId_t] = field(
        default_factory=InvertedIndex, init=False, repr=False, compare=False
    )
    _sql_target_schemas: InvertedIndex[Name, CellId_t] = field(
        default_factory=InvertedIndex, init=False, repr=False, compare=False
    )
    _sql_catalog_aliases: InvertedIndex[str, CellId_t] = field(
        default_factory=InvertedIndex, init=False, repr=False, compare=False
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
        assert cell_id not in self.cells, f"Cell {cell_id} already in graph"
        self.node_version += 1
        self._cells[cell_id] = cell
        self._children[cell_id] = set()
        self._parents[cell_id] = set()
        for name in cell.refs:
            self._referring.add(name, cell_id)
        for name in cell.deleted_refs:
            self._deleting.add(name, cell_id)
        if cell.language == "sql":
            for key in _sql_ref_index_keys(cell):
                self._sql_referring.add(key, cell_id)
            for schema in target_schemas(cell):
                self._sql_target_schemas.add(schema, cell_id)
            for alias in _sql_catalog_aliases(cell):
                self._sql_catalog_aliases.add(alias, cell_id)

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
        if cell.language == "sql":
            for key in _sql_ref_index_keys(cell):
                self._sql_referring.discard(key, cell_id)
            for schema in target_schemas(cell):
                self._sql_target_schemas.discard(schema, cell_id)
            for alias in _sql_catalog_aliases(cell):
                self._sql_catalog_aliases.discard(alias, cell_id)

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
        # Every path to `dst` ends at one of its parents and starts from one of
        # `source`'s children; check parents first so roots without parents
        # never inspect outgoing edges.
        if source == dst:
            return []
        dst_parents = self._parents.get(dst)
        if not dst_parents:
            return []
        src_children = self._children.get(source)
        if not src_children:
            return []

        # Bidirectional BFS expands the frontier with fewer incident edges one
        # level at a time, finding a shortest path while avoiding large
        # dead-end fans.
        children = self._children
        parents = self._parents
        fwd_parent: dict[CellId_t, CellId_t] = {source: source}
        bwd_child: dict[CellId_t, CellId_t] = {dst: dst}
        fwd_frontier: list[CellId_t] = [source]
        bwd_frontier: list[CellId_t] = [dst]
        fwd_edges = len(src_children)
        bwd_edges = len(dst_parents)
        meet: CellId_t | None = None

        while fwd_frontier and bwd_frontier:
            if fwd_edges < bwd_edges or (
                fwd_edges == bwd_edges and len(fwd_parent) <= len(bwd_child)
            ):
                next_frontier: list[CellId_t] = []
                next_edges = 0
                for node in fwd_frontier:
                    for cid in children[node]:
                        if cid in fwd_parent:
                            continue
                        fwd_parent[cid] = node
                        if cid in bwd_child:
                            meet = cid
                            break
                        child_deg = len(children[cid])
                        if child_deg:
                            next_frontier.append(cid)
                            next_edges += child_deg
                    if meet is not None:
                        break
                if meet is not None:
                    break
                fwd_frontier = next_frontier
                fwd_edges = next_edges
            else:
                next_frontier = []
                next_edges = 0
                for node in bwd_frontier:
                    for pid in parents[node]:
                        if pid in bwd_child:
                            continue
                        bwd_child[pid] = node
                        if pid in fwd_parent:
                            meet = pid
                            break
                        parent_deg = len(parents[pid])
                        if parent_deg:
                            next_frontier.append(pid)
                            next_edges += parent_deg
                    if meet is not None:
                        break
                if meet is not None:
                    break
                bwd_frontier = next_frontier
                bwd_edges = next_edges

        if meet is None:
            return []

        path: list[Edge] = []
        cur = meet
        while cur != source:
            prev = fwd_parent[cur]
            path.append((prev, cur))
            cur = prev
        path.reverse()
        cur = meet
        while cur != dst:
            nxt = bwd_child[cur]
            path.append((cur, nxt))
            cur = nxt
        return path
