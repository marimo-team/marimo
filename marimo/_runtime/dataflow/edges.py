# Copyright 2026 Marimo. All rights reserved.
"""Edge computation logic for cell dependencies."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from marimo import _loggers
from marimo._runtime.dataflow.topology import (
    MutableGraphTopology,
    binding_definitions as _binding_definitions,
    target_schemas as _target_schemas,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from marimo._ast.cell import CellImpl
    from marimo._ast.visitor import Name, VariableData
    from marimo._runtime.dataflow.cycles import CycleTracker
    from marimo._runtime.dataflow.definitions import DefinitionRegistry
    from marimo._runtime.dataflow.topology import GraphTopology
    from marimo._types.ids import CellId_t


LOGGER = _loggers.marimo_logger()


def register_cell_dependencies(
    cell_id: CellId_t,
    cell: CellImpl,
    topology: MutableGraphTopology,
    definitions: DefinitionRegistry,
) -> tuple[set[CellId_t], set[CellId_t]]:
    """Add a compiled cell to the dependency indexes and resolve its edges.

    The caller applies the returned parent/child edges. Cell runtime state
    is never modified.
    """
    topology.add_node(cell_id, cell)
    # Definitions must be indexed before resolving references to this cell.
    for name, variable_data in cell.variable_data.items():
        definitions.register_definition(cell_id, name, variable_data)
    return compute_edges_for_cell(cell_id, cell, topology, definitions)


def refresh_catalog_dependencies(
    cell: CellImpl,
    topology: MutableGraphTopology,
    definitions: DefinitionRegistry,
    cycles: CycleTracker | None = None,
) -> None:
    """An ATTACH change can rebind shorthand between two existing cells."""
    if cell.language != "sql":
        return
    changed = {
        name
        for name, data in cell.variable_data.items()
        if data[-1].kind == "catalog"
    }
    if not changed:
        return
    affected: set[CellId_t] = set()
    catalog_aliases = topology._sql_catalog_aliases
    for catalog_name in changed:
        if cells_for_alias := catalog_aliases.get(catalog_name):
            affected.update(cells_for_alias)
    cells_map = topology.cells
    for cid in affected:
        if cells_map[cid] is cell:
            continue
        _update_edges(cid, topology, definitions, cycles)


def _update_edges(
    cell_id: CellId_t,
    topology: MutableGraphTopology,
    definitions: DefinitionRegistry,
    cycles: CycleTracker | None,
) -> None:
    parents, children = compute_edges_for_cell(
        cell_id, topology.cells[cell_id], topology, definitions
    )
    previous = {(p, cell_id) for p in topology.parents[cell_id]} | {
        (cell_id, c) for c in topology.children[cell_id]
    }
    current = {(p, cell_id) for p in parents} | {
        (cell_id, c) for c in children
    }
    for edge in previous - current:
        topology.remove_edge(*edge)
        if cycles is not None:
            cycles.remove_cycles_with_edge(edge)
    for edge in current - previous:
        topology.add_edge(*edge)
        if cycles is not None:
            cycles.detect_cycle_for_edge(edge, topology)


def get_referring_cells(
    name: Name,
    language: Literal["python", "sql"],
    topology: GraphTopology,
    variable: VariableData | None = None,
    catalogs: frozenset[str] = frozenset(),
) -> set[CellId_t]:
    """Get all cells that have a ref to `name`.

    The variable can be either a Python variable or a SQL variable (table).
    SQL variables don't leak to Python cells, but Python variables do leak
    to SQL.

    When registering a definition, use its kind and qualification to
    distinguish SQL objects that share a name.
    """
    if language == "sql":
        raw_topology = getattr(topology, "topology", topology)
        if isinstance(raw_topology, MutableGraphTopology):
            if variable is not None and variable.kind == "schema":
                return set(raw_topology._sql_target_schemas.get(name, ()))
            candidate_ids = raw_topology._sql_referring.get(name.lower())
            if not candidate_ids:
                return set()
            cells_map = raw_topology.cells
            candidate_cells: Iterable[tuple[CellId_t, CellImpl]] = (
                (cid, cells_map[cid]) for cid in candidate_ids
            )
        else:
            candidate_cells = (
                (cid, cell)
                for cid, cell in topology.cells.items()
                if cell.language == "sql"
            )

        # For SQL, only return SQL cells that reference the name
        cells: set[CellId_t] = set()
        for cid, cell in candidate_cells:
            if variable is not None and variable.kind == "schema":
                if name in _target_schemas(cell):
                    cells.add(cid)
                continue

            sql_refs = cell.sql_refs
            for ref in cell.refs:
                sql_ref = sql_refs.get(ref)
                if sql_ref is None:
                    matches = ref == name
                elif variable is None:
                    matches = (
                        ref == name
                        or name in sql_ref.catalog_keys
                        or name.lower() in sql_ref.parts
                    )
                else:
                    matches = sql_ref.matches_definition(
                        name, variable.kind, variable.sql_ref, catalogs
                    )
                if matches:
                    cells.add(cid)
                    break

        return cells
    else:
        # For Python, return all cells that reference the name
        return set(topology.referring_cells(name))


def _is_valid_cell_reference(
    cell_id: CellId_t, variable_name: Name, topology: GraphTopology
) -> bool:
    """Check if a cell reference is valid and log errors if not."""
    if cell_id not in topology.cells:
        LOGGER.error(
            "Variable %s is defined in cell %s, but is not in the graph",
            variable_name,
            cell_id,
        )
        return False
    return True


def resolve_cell_references(
    cell_id: CellId_t,
    cell: CellImpl,
    topology: GraphTopology,
    definitions: DefinitionRegistry,
) -> dict[Name, set[CellId_t]]:
    """Resolve each reference to its defining cells using language semantics.

    Keys name the resolved bindings, including SQL qualification.
    Unresolved names and references to the cell itself are excluded.
    """
    resolved: dict[Name, set[CellId_t]] = {}
    catalogs = definitions.sql_catalogs if cell.sql_refs else frozenset()
    if cell.language == "sql":
        for schema in _target_schemas(cell):
            parents = definitions.typed_definitions.get(
                (schema, "schema"), set()
            )
            if other_parents := parents - {cell_id}:
                resolved[schema] = other_parents

    defs_map = definitions.definitions
    cells_map = topology.cells
    sql_refs = cell.sql_refs
    is_python_cell = cell.language == "python"
    for name in cell.refs:
        direct_definers = defs_map.get(name)
        sql_ref = sql_refs.get(name) if sql_refs else None
        if sql_ref is None:
            if not direct_definers:
                continue
            candidates_iter: Iterable[tuple[CellId_t, Name]] = (
                (other_id, name) for other_id in direct_definers
            )
        else:
            # A single cell may define several components of one reference.
            candidates: set[tuple[CellId_t, Name]] = (
                {(other_id, name) for other_id in direct_definers}
                if direct_definers
                else set()
            )
            for ids, candidate in definitions.find_sql_hierarchical_matches(
                sql_ref
            ):
                candidates.update((other_id, candidate) for other_id in ids)
            candidates_iter = candidates

        for other_id, variable_name in candidates_iter:
            if other_id == cell_id or not _is_valid_cell_reference(
                other_id, variable_name, topology
            ):
                continue
            other_cell = cells_map[other_id]

            # If we don't have a matching variable name, skip
            var_data = other_cell.variable_data.get(variable_name)
            if var_data is None:
                LOGGER.error(
                    "Variable %s is not defined in cell %s",
                    variable_name,
                    other_id,
                )
                continue

            for variable in _binding_definitions(var_data):
                if variable.language == "sql":
                    if is_python_cell:
                        continue
                    if sql_ref and not sql_ref.matches_definition(
                        variable_name,
                        variable.kind,
                        variable.sql_ref,
                        catalogs,
                    ):
                        continue
                binding_name = variable.binding_name(variable_name)
                resolved.setdefault(binding_name, set()).add(other_id)

    return resolved


def compute_edges_for_cell(
    cell_id: CellId_t,
    cell: CellImpl,
    topology: GraphTopology,
    definitions: DefinitionRegistry,
) -> tuple[set[CellId_t], set[CellId_t]]:
    """Compute parent and child edges for a cell being registered.

    Args:
        cell_id: The ID this cell is being registered with
        cell: The cell to compute edges for
        topology: The graph topology
        definitions: The definition registry

    Returns:
        Tuple of (parents, children) where:
        - parents: cells that this cell depends on
        - children: cells that depend on this cell
    """
    parents: set[CellId_t] = set()
    children: set[CellId_t] = set()

    catalogs = (
        definitions.sql_catalogs if cell.language == "sql" else frozenset()
    )
    # First, process the variables that this cell defines. Any cell
    # that refers to a defined variable becomes a child of this cell.
    for name, variable_data in cell.variable_data.items():
        for variable in _binding_definitions(variable_data):
            if variable.language == "python":
                referring = topology.referring_cells(name)
                if referring:
                    children.update(referring)
            else:
                children.update(
                    get_referring_cells(
                        name,
                        language=variable.language,
                        variable=variable,
                        catalogs=catalogs,
                        topology=topology,
                    )
                )

    for defining_cells in resolve_cell_references(
        cell_id, cell, topology, definitions
    ).values():
        parents.update(defining_cells)

    # Next, process the cells references. The cell becomes a child
    # of cells that define its referenced variables. We also have
    # special logic for handling references that are deleted by this cell,
    # since cells that delete variables that were defined elsewhere
    # are made children of cells that reference that variable.
    for name in cell.refs:
        # Next, any cell that deletes this referenced variable is made
        # a child of this cell. In particular, if a cell deletes a
        # variable, it becomes a child of all other cells that
        # reference that variable. This means that if two cells delete
        # the same variable, they form a cycle.
        #
        # For example, two cells
        #
        #   cell u: x
        #   cell v: del x
        #
        # v becomes a child of u.
        #
        # Another example:
        #
        #   cell u: del x
        #   cell v: del x
        #
        # u and v form a cycle.
        deleting = topology.deleting_cells(name)
        if deleting:
            referring = topology.referring_cells(name)
            if referring:
                children.update(deleting & referring)

    children.discard(cell_id)

    # Finally, if this cell deletes a variable, we make it a child of
    # all other cells that reference this variable.
    if cell.deleted_refs:
        for name in cell.deleted_refs:
            referring = topology.referring_cells(name)
            if referring:
                parents.update(referring)
        parents.discard(cell_id)

    return parents, children
