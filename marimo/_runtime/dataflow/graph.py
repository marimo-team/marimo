# Copyright 2026 Marimo. All rights reserved.
"""Graph coordinator that orchestrates all dataflow components."""

from __future__ import annotations

import threading
from copy import copy
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Literal

from marimo import _loggers
from marimo._ast.variables import is_mangled_local
from marimo._runtime.dataflow import edges
from marimo._runtime.dataflow.cycles import CycleTracker
from marimo._runtime.dataflow.definitions import DefinitionRegistry
from marimo._runtime.dataflow.topology import (
    GraphTopology,
    MutableGraphTopology,
)
from marimo._utils.code import code_key

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Set as AbstractSet

    from marimo._ast.cell import CellImpl
    from marimo._ast.visitor import ImportData, Name, VariableData
    from marimo._types.ids import CellId_t

LOGGER = _loggers.marimo_logger()


@dataclass(frozen=True)
class DirectedGraph(GraphTopology):
    """Main entry point that coordinates all graph operations.

    Responsibilities:
    - Coordinate topology, definitions, cycles
    - Execute register_cell/delete_cell operations
    - Maintain thread safety
    - Delegate to specialists
    """

    topology: MutableGraphTopology = field(
        default_factory=MutableGraphTopology
    )
    definition_registry: DefinitionRegistry = field(
        default_factory=DefinitionRegistry
    )
    cycle_tracker: CycleTracker = field(default_factory=CycleTracker)

    # This lock must be acquired during methods that mutate the graph; it's
    # only needed because a graph is shared between the kernel and the code
    # completion service. It should almost always be uncontended.
    lock: threading.Lock = field(default_factory=threading.Lock)

    def is_cell_cached(self, cell_id: CellId_t, code: str) -> bool:
        """Whether a cell with id `cell_id` and code `code` is in the graph."""
        return (
            cell_id in self.topology.cells
            and code_key(code) == self.topology.cells[cell_id].key
        )

    def get_defining_cells(self, name: Name) -> set[CellId_t]:
        """Get all cells that define name.

        This is a singleton for well-formed graphs.
        """
        return self.definition_registry.get_defining_cells(name)

    def get_referring_cells(
        self, name: Name, language: Literal["python", "sql"]
    ) -> set[CellId_t]:
        """Get all cells that have a ref to `name`.

        The variable can be either a Python variable or a SQL variable (table).
        SQL variables don't leak to Python cells, but Python variables do leak
        to SQL.

        Only does a local analysis of refs, without taking into consideration
        whether refs are defined by other cells.
        """
        return edges.get_referring_cells(name, language, self.topology)

    def register_cell(self, cell_id: CellId_t, cell: CellImpl) -> None:
        """Add a cell to the graph.

        Mutates the graph, acquiring `self.lock`.

        Requires that `cell_id` is not already in the graph.
        """
        LOGGER.debug("Acquiring graph lock to register cell %s", cell_id)
        with self.lock:
            LOGGER.debug("Acquired graph lock.")
            assert cell_id not in self.topology.cells

            parents, children = edges.register_cell_dependencies(
                cell_id, cell, self.topology, self.definition_registry
            )

            # Add edges to topology. `cell_id` has no outgoing edges yet, so
            # incoming parent edges cannot close a cycle.
            for parent_id in parents:
                self.topology.add_edge(parent_id, cell_id)

            if children:
                for child_id in children:
                    self.topology.add_edge(cell_id, child_id)
                if self.topology.parents[cell_id]:
                    topo_children = self.topology.children
                    active_children = [
                        child_id
                        for child_id in children
                        if topo_children[child_id]
                    ]
                    if len(active_children) == 1:
                        self.cycle_tracker.detect_cycle_for_edge(
                            (cell_id, active_children[0]), self.topology
                        )
                    elif active_children:
                        ancestors = self.topology.ancestors(cell_id)
                        for child_id in active_children:
                            if child_id in ancestors:
                                self.cycle_tracker.detect_cycle_for_edge(
                                    (cell_id, child_id), self.topology
                                )

            edges.refresh_catalog_dependencies(
                cell,
                self.topology,
                self.definition_registry,
                self.cycle_tracker,
            )

        LOGGER.debug("Registered cell %s and released graph lock", cell_id)
        stale_ancestor, disabled_ancestor = self._ancestor_stale_and_disabled(
            cell_id
        )
        if stale_ancestor:
            self.set_stale({cell_id})

        if disabled_ancestor:
            cell.set_runtime_state(status="disabled-transitively")

    def _ancestor_stale_and_disabled(
        self, cell_id: CellId_t
    ) -> tuple[bool, bool]:
        """Check whether any ancestor is stale or disabled in one traversal."""
        cells, parents = self.topology.cells, self.topology.parents
        cur_parents = parents[cell_id]
        if not cur_parents:
            return False, False
        seen = {cell_id}
        stack: list[CellId_t] = []
        any_stale = False
        any_disabled = False
        while True:
            for parent in cur_parents:
                if parent in seen:
                    continue
                seen.add(parent)
                parent_cell = cells[parent]
                if not any_stale and parent_cell.stale:
                    any_stale = True
                if not any_disabled and parent_cell.config.disabled:
                    any_disabled = True
                if any_stale and any_disabled:
                    return True, True
                stack.append(parent)
            if not stack:
                return any_stale, any_disabled
            cur_parents = parents[stack.pop()]

    def _is_any_ancestor(
        self, cell_id: CellId_t, predicate: Callable[[CellImpl], bool]
    ) -> bool:
        """Check if any ancestor satisfies `predicate`, stopping at the first."""
        cells, parents = self.topology.cells, self.topology.parents
        cur_parents = parents[cell_id]
        if not cur_parents:
            return False
        seen = {cell_id}
        stack: list[CellId_t] = []
        while True:
            for parent in cur_parents:
                if parent in seen:
                    continue
                if predicate(cells[parent]):
                    return True
                seen.add(parent)
                stack.append(parent)
            if not stack:
                return False
            cur_parents = parents[stack.pop()]

    def is_any_ancestor_stale(self, cell_id: CellId_t) -> bool:
        """Check if any ancestor of a cell is stale."""
        return self._is_any_ancestor(cell_id, lambda cell: cell.stale)

    def is_any_ancestor_disabled(self, cell_id: CellId_t) -> bool:
        """Check if any ancestor of a cell is disabled."""
        return self._is_any_ancestor(
            cell_id, lambda cell: cell.config.disabled
        )

    def is_any_ancestor_errored(self, cell_id: CellId_t) -> bool:
        """Check if any ancestor of a cell has an error."""
        return self._is_any_ancestor(
            cell_id,
            lambda cell: (
                cell.run_result_status in ("exception", "marimo-error")
            ),
        )

    def disable_cell(self, cell_id: CellId_t) -> None:
        """Disables a cell in the graph.

        Does not mutate the graph (but does mutate cell statuses).

        Returns the ids of descendants that are disabled transitively.
        """
        if cell_id not in self.topology.cells:
            raise ValueError(f"Cell {cell_id} not found")

        from marimo._runtime.dataflow import transitive_closure

        for cid in transitive_closure(self, {cell_id}) - {cell_id}:
            cell = self.topology.cells[cid]
            cell.set_runtime_state(status="disabled-transitively")

    def enable_cell(self, cell_id: CellId_t) -> set[CellId_t]:
        """Enables a cell in the graph.

        Does not mutate the graph (but does mutate cell statuses).

        Returns:
        - set of cells that were stale and should be re-run
        """
        if cell_id not in self.topology.cells:
            raise ValueError(f"Cell {cell_id} not found")

        from marimo._runtime.dataflow import transitive_closure

        descendants = transitive_closure(self, {cell_id})
        cells = self.topology.cells
        parents = self.topology.parents

        # Collect disabled roots across `descendants` and their ancestors in
        # one reverse traversal, touching each node at most once.
        relevant: set[CellId_t] = set(descendants)
        stack: list[CellId_t] = list(descendants)
        disabled_roots: list[CellId_t] = [
            cid for cid in descendants if cells[cid].config.disabled
        ]
        while stack:
            for parent in parents[stack.pop()]:
                if parent not in relevant:
                    relevant.add(parent)
                    if cells[parent].config.disabled:
                        disabled_roots.append(parent)
                    stack.append(parent)

        still_disabled: set[CellId_t] = set()
        if disabled_roots:
            children = self.topology.children
            still_disabled = set(disabled_roots)
            fwd_stack = list(disabled_roots)
            while fwd_stack:
                for child_id in children[fwd_stack.pop()]:
                    if child_id in relevant and child_id not in still_disabled:
                        still_disabled.add(child_id)
                        fwd_stack.append(child_id)

        cells_to_run: set[CellId_t] = set()
        for cid in descendants:
            if cid not in still_disabled:
                child = cells[cid]
                if child.stale:
                    # cell was previously disabled, is no longer
                    # disabled, and is stale: needs to run.
                    cells_to_run.add(cid)
                if child.disabled_transitively:
                    # cell is no longer disabled: status -> idle
                    child.set_runtime_state("idle")
        return cells_to_run

    def delete_cell(self, cell_id: CellId_t) -> set[CellId_t]:
        """Removes a cell from the graph.

        Mutates the graph, acquiring `self.lock`.

        Returns the ids of the children of the removed cell.
        """
        LOGGER.debug("Acquiring graph lock to delete cell %s", cell_id)
        with self.lock:
            LOGGER.debug("Acquired graph lock to delete cell %s", cell_id)
            if cell_id not in self.topology.cells:
                raise ValueError(f"Cell {cell_id} not found")

            # Grab a reference to children before we remove it
            children = self.topology.children[cell_id].copy()

            # Removing this cell from its defs' definer sets
            cell = self.topology.cells[cell_id]
            self.definition_registry.unregister_definitions(
                cell_id, cell.variable_data
            )

            # Remove cycles that are broken from removing this cell
            self.cycle_tracker.remove_cycles_with_node(cell_id)

            # Purge this cell from the graph topology
            self.topology.remove_node(cell_id)
            edges.refresh_catalog_dependencies(
                cell,
                self.topology,
                self.definition_registry,
                self.cycle_tracker,
            )

        LOGGER.debug("Deleted cell %s and Released graph lock.", cell_id)
        return children

    def disabled_cells(self) -> frozenset[CellId_t]:
        """Return the explicitly disabled cells and all their descendants."""
        from marimo._runtime.dataflow import transitive_closure

        roots = {
            cid for cid, cell in self.cells.items() if cell.config.disabled
        }
        return frozenset(transitive_closure(self, roots))

    def is_disabled(self, cell_id: CellId_t) -> bool:
        """Check if a cell is disabled (directly or transitively)."""
        if cell_id not in self.topology.cells:
            raise ValueError(f"Cell {cell_id} not in graph.")
        cell = self.topology.cells[cell_id]
        return cell.config.disabled or self.is_any_ancestor_disabled(cell_id)

    def get_imports(
        self, cell_id: CellId_t | None = None
    ) -> dict[Name, ImportData]:
        """Get imports from cell(s)."""
        imports = {}
        cells = (
            self.topology.cells.values()
            if cell_id is None
            else [self.topology.cells[cell_id]]
        )
        for cell in cells:
            for imported in cell.imports:
                imports[imported.definition] = imported
        return imports

    def get_multiply_defined(self) -> list[Name]:
        """Return a list of names that are defined in multiple cells."""
        return [name for name, _ in self.get_multiply_defined_conflicts()]

    def get_multiply_defined_conflicts(
        self,
    ) -> list[tuple[Name, set[CellId_t]]]:
        """Return multiply-defined names with their conflicting cells."""
        return self.definition_registry.get_multiply_defined()

    def get_deleted_nonlocal_ref(self) -> list[Name]:
        """Get names that are deleted but defined elsewhere."""
        names: list[Name] = []
        for cell in self.topology.cells.values():
            for ref in cell.deleted_refs:
                if ref in self.definition_registry.definitions:
                    names.append(ref)
        return names

    def set_stale(
        self, cell_ids: set[CellId_t], prune_imports: bool = False
    ) -> None:
        """Mark cells as stale (need re-execution)."""
        from marimo._runtime.dataflow import (
            get_import_block_relatives,
            transitive_closure,
        )

        relatives = (
            None if not prune_imports else get_import_block_relatives(self)
        )

        for cid in transitive_closure(self, cell_ids, relatives=relatives):
            self.topology.cells[cid].set_stale(stale=True)

    def get_stale(self) -> set[CellId_t]:
        """Get all stale cells."""
        return {cid for cid, cell in self.topology.cells.items() if cell.stale}

    def get_transitive_references(
        self,
        refs: set[Name],
        inclusive: bool = True,
        predicate: Callable[[Name, VariableData], bool] | None = None,
    ) -> set[Name]:
        """Return a set of the passed-in cells' references and their
        references on the block (function / class) level.

        If inclusive, includes the references of the passed-in cells in the
        set.

        If predicate, only references satisfying predicate(ref) are included
        """
        # TODO: Consider caching on the graph level and updating on register /
        # delete
        definitions = self.definition_registry.definitions
        def_keys = definitions.keys()
        cells_map = self.topology.cells
        processed: set[Name] = set()
        queue: set[Name] = refs & def_keys

        while queue:
            # Should ideally be one cell per ref, but for completion, stay
            # agnostic to potential cycles.
            cells = {
                cell_id
                for ref in queue
                for cell_id in definitions.get(ref, ())
            }

            for cell_id in cells:
                data = cells_map[cell_id].variable_data
                newly_processed = data.keys() & queue
                processed.update(newly_processed)
                queue.difference_update(newly_processed)
                for variable in newly_processed:
                    # variables can be defined multiple times in a single
                    # cell ...
                    for datum in data[variable]:
                        if predicate is None or predicate(variable, datum):
                            for req in datum.required_refs:
                                if req in processed:
                                    continue
                                if req in def_keys:
                                    queue.add(req)
                                elif is_mangled_local(req, cell_id):
                                    # Private variables referenced by public
                                    # functions have to be included.
                                    processed.add(req)

        if inclusive:
            return processed | refs
        return processed - refs

    def copy(self, filename: str | None = None) -> DirectedGraph:
        """Recompile the graph while preserving runtime import state.

        This is mainly useful in the case where recompilation must be done
        due to a dynamically changing notebook, where the line cache must be
        consistent with the cell code, e.g. for debugging.
        """
        from marimo._ast.compiler import compile_cell

        graph = DirectedGraph()
        with self.lock:
            for cid, old_cell in self.topology.cells.items():
                cell = compile_cell(
                    old_cell.code,
                    cell_id=cid,
                    filename=filename,
                )
                # Recompilation must preserve cell configuration and imports.
                cell = replace(
                    cell,
                    config=copy(old_cell.config),
                    import_workspace=old_cell.import_workspace,
                )
                # Reregister
                graph.register_cell(cid, cell)
        return graph

    @property
    def cells(self) -> Mapping[CellId_t, CellImpl]:
        """Get the cells dictionary."""
        return self.topology.cells

    @property
    def parents(self) -> Mapping[CellId_t, set[CellId_t]]:
        """Get the parents dictionary."""
        return self.topology.parents

    @property
    def children(self) -> Mapping[CellId_t, set[CellId_t]]:
        """Get the children dictionary."""
        return self.topology.children

    def get_path(
        self, source: CellId_t, dst: CellId_t
    ) -> list[tuple[CellId_t, CellId_t]]:
        """Get a path from `source` to `dst`, if any."""
        return self.topology.get_path(source, dst)

    def referring_cells(self, name: Name) -> AbstractSet[CellId_t]:
        """Get all cells that have a ref to `name`, as a live view."""
        return self.topology.referring_cells(name)

    def deleting_cells(self, name: Name) -> AbstractSet[CellId_t]:
        """Get all cells that delete `name`, as a live view."""
        return self.topology.deleting_cells(name)

    def descendants(self, cell_id: CellId_t) -> set[CellId_t]:
        """Get all descendants of a cell."""
        return self.topology.descendants(cell_id)

    def ancestors(self, cell_id: CellId_t) -> set[CellId_t]:
        """Get all ancestors of a cell."""
        return self.topology.ancestors(cell_id)

    @property
    def definitions(self) -> Mapping[Name, set[CellId_t]]:
        """Get the definitions dictionary."""
        return self.definition_registry.definitions

    @property
    def cycles(self) -> set[tuple[tuple[CellId_t, CellId_t], ...]]:
        """Get the cycles set."""
        return self.cycle_tracker.cycles
