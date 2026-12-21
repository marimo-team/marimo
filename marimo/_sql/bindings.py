# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from marimo._ast.sql_visitor import (
    SQLKind,
    SQLRef,
    qualified_schema_name,
    sql_identifier_key,
)
from marimo._dependencies.dependencies import DependencyManager

if TYPE_CHECKING:
    from collections.abc import Sequence

    from marimo._ast.cell import CellImpl


@dataclass(frozen=True)
class SQLBinding:
    """A SQL definition, named as declared in the notebook."""

    name: str
    kind: SQLKind
    ref: SQLRef | None = None

    def matches(
        self, ref: SQLRef, catalogs: frozenset[str] = frozenset()
    ) -> bool:
        if self.kind == "schema":
            return self.name == ref.qualified_schema
        return ref.matches_definition(
            self.ref.table if self.ref is not None else self.name,
            self.kind,
            self.ref,
            catalogs,
        )


def get_sql_bindings(cell: CellImpl) -> list[SQLBinding]:
    """Resolve declared SQL objects against the live default DuckDB catalog.

    Static definitions alone cannot distinguish a successful CREATE from one
    skipped by a conditional or an exception earlier in the cell.
    """
    candidates = []
    for name, definitions in cell.variable_data.items():
        variable = definitions[-1]
        if variable.kind not in ("table", "view", "schema", "catalog"):
            continue
        candidates.append(
            SQLBinding(
                variable.binding_name(name),
                cast(SQLKind, variable.kind),
                variable.sql_ref,
            )
        )
    return existing_sql_bindings(candidates)


def existing_sql_bindings(
    candidates: Sequence[SQLBinding],
) -> list[SQLBinding]:
    """Return the SQL bindings whose objects still exist in this runtime."""
    if not candidates or not DependencyManager.duckdb.has():
        return []

    import duckdb

    try:
        current = duckdb.sql("SELECT current_database(), current_schema()")
        if current is None:
            return []
        rows = current.fetchall()
        database, schema = rows[0] if rows else ("memory", "main")
        database, schema = database.lower(), schema.lower()
        catalog_result = duckdb.sql(
            "SELECT database_name FROM duckdb_databases()"
        )
        if catalog_result is None:
            return []
        catalogs = {row[0].lower() for row in catalog_result.fetchall()}
        catalog_keys = {sql_identifier_key(name) for name in catalogs}
        schema_result = duckdb.sql(
            "SELECT database_name, schema_name FROM duckdb_schemas()"
        )
        if schema_result is None:
            return []
        schemas = set()
        for db, namespace in schema_result.fetchall():
            schemas.add(qualified_schema_name(namespace, db))
            if db.lower() == database:
                schemas.add(qualified_schema_name(namespace, None))
        relation_result = duckdb.sql(
            "SELECT database_name, schema_name, table_name, 'table' "
            "FROM duckdb_tables() UNION ALL "
            "SELECT database_name, schema_name, view_name, 'view' "
            "FROM duckdb_views()"
        )
        if relation_result is None:
            return []
        relations = {
            tuple(part.lower() for part in row)
            for row in relation_result.fetchall()
        }
    except duckdb.Error:
        # An aborted transaction can make catalog inspection unavailable.
        return []

    bound = []
    for candidate in candidates:
        if candidate.kind == "catalog":
            exists = candidate.name in catalog_keys
        elif candidate.kind == "schema":
            exists = candidate.name in schemas
        else:
            ref = candidate.ref
            assert ref is not None
            catalog = ref.catalog or database
            namespace = ref.schema or schema
            if ref.catalog is None and ref.schema in catalogs:
                catalog, namespace = ref.schema, "main"
            exists = (
                catalog,
                namespace,
                ref.table,
                candidate.kind,
            ) in relations
            if ref.catalog is None and ref.schema in (None, "main"):
                # Unqualified and main-qualified names also resolve temp tables.
                exists |= (
                    "temp",
                    "main",
                    ref.table,
                    candidate.kind,
                ) in relations
        if exists:
            bound.append(candidate)
    return bound
