# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import ast
import os
import re
from dataclasses import dataclass, field
from textwrap import dedent
from typing import Any, Literal

from marimo import _loggers
from marimo._dependencies.dependencies import DependencyManager
from marimo._sql.sql_quoting import quote_sql_identifier

LOGGER = _loggers.marimo_logger()

COMMON_FILE_EXTENSIONS = (
    ".csv",
    ".parquet",
    ".json",
    ".txt",
    ".db",
    ".tsv",
    ".xlsx",
)

SQLKind = Literal["table", "view", "schema", "catalog"]

# DuckDB refuses these inferred ATTACH names and appends "_db".
_RESERVED_ATTACH_CATALOGS = frozenset({"main", "temp", "system"})


def _strip_attach_scheme(path: str) -> str:
    """Remove a DuckDB extension prefix such as `md:` or `sqlite:`."""
    colon = path.find(":")
    if colon < 2 or path[colon : colon + 3] == "://":
        return path
    prefix = path[:colon]
    if not all(ch.isalnum() or ch == "_" for ch in prefix):
        return path
    return path[colon + 1 :]


def _catalog_name_from_attach_path(path: str) -> str:
    """Derive the catalog name DuckDB assigns to an ATTACH path.

    DuckDB uses the file basename up to the first non-empty dotted part, so
    `data/my.v2.db` becomes `my`. Directory prefixes are not part of the name.
    """
    if path in ("", ":memory:"):
        return "memory"

    path = _strip_attach_scheme(path).split("?", 1)[0]
    # Unix DuckDB accepts only `/`; Windows also treats `/` as a separator.
    if os.name == "nt":
        path = path.replace("/", "\\")
        separator = "\\"
    else:
        separator = "/"
    filename = path.rstrip(separator).rsplit(separator, 1)[-1]
    # String split on "." skips empty parts, matching `.hidden.db` -> `hidden`.
    parts = [part for part in filename.split(".") if part]
    catalog = parts[0] if parts else filename
    if catalog.lower() in _RESERVED_ATTACH_CATALOGS:
        return f"{catalog}_db"
    return catalog


class SQLVisitor(ast.NodeVisitor):
    """
    Find any SQL queries in the AST.
    This should be inside a function called `.execute` or `.sql`.
    """

    def __init__(self, raw: bool = False) -> None:
        super().__init__()
        self._sqls: list[str] = []
        self._raw = raw

    def visit_Call(self, node: ast.Call) -> None:
        # Check if the call is a method call and the method is named
        # either 'execute' or 'sql'
        if isinstance(node.func, ast.Attribute) and node.func.attr in (
            "execute",
            "sql",
        ):
            # Check if there are arguments and the first argument is a
            # string or f-string
            if node.args:
                first_arg = node.args[0]
                sql: str | None = None
                if isinstance(first_arg, ast.Constant):
                    sql = first_arg.value
                elif isinstance(first_arg, ast.JoinedStr):
                    if self._raw:
                        sql = dedent(_extract_raw_f_string(first_arg))
                    else:
                        sql = normalize_sql_f_string(first_arg)

                if sql is not None:
                    # Append the SQL query to the list
                    self._sqls.append(sql)
        # Continue walking through the AST
        self.generic_visit(node)

    def get_sqls(self) -> list[str]:
        return self._sqls


def _extract_raw_f_string(node: ast.JoinedStr) -> str:
    """
    Reconstruct the body of an f-string AST node as source text.

    Literal parts have backslashes and braces escaped, because callers such as
    the Markdown exporter paste the result back into a triple-quoted f-string.
    As a consequence, an invalid escape sequence is written back doubled.
    """
    parts: list[str] = []
    for part in node.values:
        if isinstance(part, ast.Constant) and isinstance(part.value, str):
            parts.append(
                part.value.replace("\\", "\\\\")
                .replace("{", "{{")
                .replace("}", "}}")
            )
        else:
            parts.append(ast.unparse(part))
    return "".join(parts)


def normalize_sql_f_string(node: ast.JoinedStr) -> str:
    """
    Normalize a f-string to a string by joining the parts.

    We add placeholder for {...} expressions in the f-string.
    This is so we can create a valid SQL query to be passed to
    other utilities.

    The placeholder "1" is used instead of "null" because it's valid in more
    SQL contexts. For example, interval expressions like `interval '{days} days'`
    become `interval '1 days'` which parses correctly, whereas `interval 'null days'`
    would cause a parsing error (issue #7717).
    """

    def print_part(part: ast.expr) -> str:
        if isinstance(part, ast.FormattedValue):
            return print_part(part.value)
        elif isinstance(part, ast.JoinedStr):
            return normalize_sql_f_string(part)
        elif isinstance(part, ast.Constant):
            return str(part.value)
        else:
            # Use "1" as placeholder - it's valid in more SQL contexts than "null"
            # (e.g., interval expressions like `interval '1 days'`)
            return "1"

    result = "".join(print_part(part) for part in node.values)
    return result


class _TokenExtractor:
    def __init__(self, sql_statement: str, tokens: list[Any]) -> None:
        # DuckDB token positions are UTF-8 byte offsets.
        self.sql_statement = sql_statement.encode("utf-8")
        self.tokens = tokens

    def token_str(self, i: int) -> str:
        sql_statement, tokens = self.sql_statement, self.tokens
        token = tokens[i]
        start = token[0]

        # If it starts with a quote, find the matching end quote
        if sql_statement.startswith(b'"', start):
            end = sql_statement.find(b'"', start + 1) + 1
        elif sql_statement.startswith(b"'", start):
            end = sql_statement.find(b"'", start + 1) + 1
        elif sql_statement.startswith(b"e'", start):
            start += 1
            end = sql_statement.find(b"'", start + 1) + 1
        else:
            # For non-quoted tokens, find until space or comment
            maybe_end = re.search(rb"[\s\-/]", sql_statement[start:])
            end = (
                start + maybe_end.start() if maybe_end else len(sql_statement)
            )
            if i + 1 < len(tokens):
                # For tokens squashed together e.g. '(select' or 'x);;'
                # in (select * from x);;
                end = min(end, tokens[i + 1][0])

        return sql_statement[start:end].decode("utf-8")

    def is_keyword(self, i: int, match: str) -> bool:
        import duckdb

        if self.tokens[i][1] != duckdb.token_type.keyword:
            return False
        return self.token_str(i).lower() == match

    def strip_quotes(self, token: str) -> str:
        if token.startswith('"') and token.endswith('"'):
            return token.strip('"')
        elif token.startswith("'") and token.endswith("'"):
            return token.strip("'")
        return token


def sql_identifier_key(identifier: str) -> str:
    """Preserve part boundaries in binding keys such as "a.b".t and a.b.t."""
    identifier = identifier.lower()
    return (
        quote_sql_identifier(identifier) if "." in identifier else identifier
    )


def _qualified_name(parts: list[str]) -> str:
    return ".".join(map(sql_identifier_key, parts))


def qualified_schema_name(schema: str, catalog: str | None) -> str:
    if catalog is None or catalog.lower() == "memory":
        return _qualified_name([schema])
    return _qualified_name([catalog, schema])


@dataclass
class SQLDefs:
    tables: list[SQLRef] = field(default_factory=list)
    views: list[SQLRef] = field(default_factory=list)
    schemas: list[str] = field(default_factory=list)
    catalogs: list[str] = field(default_factory=list)
    use_catalog: str | None = None

    # The schemas referenced in the CREATE SQL statement
    reffed_schemas: list[str] = field(default_factory=list)
    # The catalogs referenced in the CREATE SQL statement
    reffed_catalogs: list[str] = field(default_factory=list)


def find_sql_defs(
    sql_statement: str, *, default_catalog: str = "memory"
) -> SQLDefs:
    """
    Find the tables, views, schemas, and catalogs created/attached in a SQL statement.

    This function uses the DuckDB tokenizer to find the tables created
    and schemas attached in a SQL statement. It returns a list of the table
    names created, views created, schemas created, and catalogs attached in the
    statement.

    Args:
        sql_statement: The SQL statement to parse.
        default_catalog: Catalog in effect before this statement.

    Returns:
        SQLDefs
    """
    if not DependencyManager.duckdb.has():
        return SQLDefs()

    import duckdb

    tokens = duckdb.tokenize(sql_statement)
    # DuckDB 2 emits comments as tokens; definition matching needs only syntax.
    comment_type = getattr(duckdb.token_type, "comment", None)
    if comment_type is not None:
        tokens = [token for token in tokens if token[1] != comment_type]
    token_extractor = _TokenExtractor(
        sql_statement=sql_statement, tokens=tokens
    )
    use_catalog: str | None = None
    created_tables: list[SQLRef] = []
    created_views: list[SQLRef] = []
    created_schemas: list[str] = []
    created_catalogs: list[str] = []

    reffed_schemas: list[str] = []
    reffed_catalogs: list[str] = []
    i = 0

    # See
    #
    #   https://duckdb.org/docs/sql/statements/create_table#syntax
    #   https://duckdb.org/docs/sql/statements/create_view#syntax
    #
    # for the CREATE syntax, and
    #
    #   https://duckdb.org/docs/sql/statements/attach#attach-syntax
    #
    # for ATTACH syntax
    while i < len(tokens):
        if (
            token_extractor.is_keyword(i, "use")
            and (i == 0 or token_extractor.token_str(i - 1) == ";")
            and i + 1 < len(tokens)
            and tokens[i + 1][1]
            in (
                duckdb.token_type.identifier,
                duckdb.token_type.keyword,
                duckdb.token_type.string_const,
            )
        ):
            i += 1
            target = token_extractor.strip_quotes(
                token_extractor.token_str(i)
            ).lower()
            # main is the default schema of the current catalog.
            if target != "main":
                use_catalog = default_catalog = target
        elif token_extractor.is_keyword(i, "create"):
            # CREATE TABLE, CREATE VIEW, CREATE SCHEMA have the same syntax
            i += 1
            if i < len(tokens) and token_extractor.is_keyword(i, "or"):
                i += 2  # Skip 'OR REPLACE'
            temporary = i < len(tokens) and (
                token_extractor.is_keyword(i, "temporary")
                or token_extractor.is_keyword(i, "temp")
            )
            if temporary:
                i += 1  # Skip 'TEMPORARY' or 'TEMP'

            # DuckDB 1.x tokenizes SECURE as an identifier.
            if (
                i + 1 < len(tokens)
                and token_extractor.token_str(i).lower() == "secure"
                and token_extractor.is_keyword(i + 1, "view")
            ):
                i += 1

            is_table = False
            is_view = False
            is_schema = False

            if i < len(tokens) and (
                (is_table := token_extractor.is_keyword(i, "table"))
                or (is_view := token_extractor.is_keyword(i, "view"))
                or (is_schema := token_extractor.is_keyword(i, "schema"))
            ):
                i += 1
                if i < len(tokens) and token_extractor.is_keyword(i, "if"):
                    i += 3  # Skip 'IF NOT EXISTS'
                if i < len(tokens):
                    # Get table name parts, this could be:
                    # - catalog.schema.table
                    # - catalog.table (this is shorthand for catalog.main.table)
                    # - table

                    parts: list[str] = []
                    while i < len(tokens):
                        part = token_extractor.strip_quotes(
                            token_extractor.token_str(i)
                        )
                        parts.append(part)
                        # next token is a dot, so we continue getting parts
                        if (
                            i + 1 < len(tokens)
                            and token_extractor.token_str(i + 1) == "."
                        ):
                            i += 2
                            continue
                        break

                    # Assert parts is either 1, 2, or 3
                    if len(parts) not in (1, 2, 3):
                        LOGGER.warning(
                            "Unexpected number of parts in CREATE TABLE: %s",
                            parts,
                            extra={"parts": parts},
                        )

                    if is_table or is_view:
                        relations = (
                            created_tables if is_table else created_views
                        )
                        target_catalog = (
                            "temp" if temporary else default_catalog
                        )
                        relations.append(
                            SQLRef.from_parts(
                                parts, default_catalog=target_catalog
                            )
                        )
                        # add the catalog and schema if exist
                        if len(parts) == 3:
                            reffed_catalogs.append(parts[0])
                            reffed_schemas.append(parts[1])
                        if len(parts) == 2:
                            reffed_catalogs.append(parts[0])
                    elif is_schema:
                        catalog = parts[0] if len(parts) == 2 else None
                        created_schemas.append(
                            qualified_schema_name(
                                parts[-1], catalog or default_catalog
                            )
                        )
                        if catalog is not None:
                            reffed_catalogs.append(catalog)
        elif token_extractor.is_keyword(i, "attach"):
            catalog_name = None
            i += 1
            if i < len(tokens) and token_extractor.is_keyword(i, "database"):
                i += 1  # Skip 'DATABASE'
            if i < len(tokens) and token_extractor.is_keyword(i, "if"):
                i += 3  # Skip "IF NOT EXISTS"
            if i < len(tokens):
                catalog_name = _catalog_name_from_attach_path(
                    token_extractor.strip_quotes(token_extractor.token_str(i))
                )
            if i + 1 < len(tokens) and token_extractor.is_keyword(i + 1, "as"):
                # Skip over database-path 'AS'
                i += 2
                # AS clause gets precedence in creating database
                if i < len(tokens):
                    catalog_name = token_extractor.strip_quotes(
                        token_extractor.token_str(i)
                    )
            if catalog_name is not None:
                created_catalogs.append(catalog_name)

        i += 1

    # Remove 'memory' from catalogs, as this is the default and doesn't have a def
    if "memory" in reffed_catalogs:
        reffed_catalogs.remove("memory")
    # Remove 'main' from schemas, as this is the default and doesn't have a def
    if "main" in reffed_schemas:
        reffed_schemas.remove("main")

    return SQLDefs(
        tables=created_tables,
        views=created_views,
        schemas=created_schemas,
        catalogs=created_catalogs,
        use_catalog=use_catalog,
        reffed_schemas=reffed_schemas,
        reffed_catalogs=reffed_catalogs,
    )


@dataclass(frozen=True)
class SQLRef:
    # Tables are synonymous with views,
    # since we can't know the difference in queries
    table: str
    schema: str | None = None
    catalog: str | None = None
    default_catalog: str = "memory"

    @classmethod
    def from_parts(
        cls,
        parts: list[str],
        *,
        default_catalog: str = "memory",
    ) -> SQLRef:
        if len(parts) == 3:
            catalog, schema, table = parts
            return cls(table.lower(), schema.lower(), catalog.lower())
        if len(parts) == 2:
            schema, table = (part.lower() for part in parts)
            # USE db identifies db.t as shorthand for db.main.t.
            if schema == default_catalog and default_catalog != "memory":
                return cls(table, "main", default_catalog)
            return cls(table, schema, default_catalog=default_catalog)
        return cls(parts[0].lower() if len(parts) == 1 else "")

    @property
    def parts(self) -> list[str]:
        return [
            part
            for part in (self.catalog, self.schema, self.table)
            if part is not None
        ]

    @property
    def qualified_name(self) -> str:
        """Index two-part names by the catalog selected in this SQL block."""
        # Keep the declared spelling for default and temporary bindings.
        if self.catalog is None and self.default_catalog not in (
            "memory",
            "temp",
        ):
            return _qualified_name([self.default_catalog, *self.parts])
        return _qualified_name(self.parts)

    @property
    def qualified_schema(self) -> str | None:
        if self.schema is None:
            return None
        return qualified_schema_name(
            self.schema, self.catalog or self.default_catalog
        )

    @property
    def catalog_alias(self) -> str | None:
        if self.catalog is None and self.schema is not None:
            return sql_identifier_key(self.schema)
        return None

    @property
    def catalog_keys(self) -> tuple[str, ...]:
        if self.catalog is not None:
            return (sql_identifier_key(self.catalog),)
        qualifier = self.catalog_alias
        if qualifier is None:
            return ()
        # USE db; FROM s.t depends on db, and s may itself be a catalog.
        if self.default_catalog in ("memory", "temp"):
            return (qualifier,)
        return (sql_identifier_key(self.default_catalog), qualifier)

    def _namespace(self, catalogs: frozenset[str]) -> tuple[str, str | None]:
        # An attached catalog takes its own default schema across USE changes.
        alias = self.catalog_alias
        if alias is not None and (
            alias in ("memory", "temp") or alias in catalogs
        ):
            assert self.schema is not None
            return self.schema, "main"
        return self.catalog or self.default_catalog, self.schema

    def contains_hierarchical_ref(self, ref: str, kind: str) -> bool:
        if kind in ("table", "view"):
            return ref == self.table
        if kind == "catalog":
            return ref in self.catalog_keys
        return False

    def matches_definition(
        self,
        name: str,
        kind: str,
        definition: SQLRef | None,
        catalogs: frozenset[str] = frozenset(),
    ) -> bool:
        """Match a binding without splitting dots inside quoted identifiers."""
        if not self.contains_hierarchical_ref(name, kind):
            return False
        if (
            definition is None
            or self.schema is None
            or definition.schema is None
        ):
            return True
        source = definition._namespace(catalogs)
        target = self._namespace(catalogs)
        if target == source:
            return True
        if (
            self.catalog is None
            and self.schema == "main"
            and source == ("temp", "main")
        ):
            return True
        # An unknown qualifier can still alias an explicit catalog.main.
        return (self.catalog is None and source == (self.schema, "main")) or (
            definition.catalog is None
            and target == (definition.schema, "main")
        )


def find_sql_refs(sql_statement: str) -> set[SQLRef]:
    """
    Find table and schema references in a SQL statement.

    Args:
        sql_statement: The SQL statement to parse.

    Returns:
        A set of unique SQLRefs, one for each table reference in the statement.
        Eg. SELECT * FROM schema1.test_table INNER JOIN schema2.test_table2
        would return two SQLRefs, one for the first table and one for the second.

    Note:
        When providing only a single qualification,
        DuckDB will interpret as either a catalog or a schema, as long as there are no conflicts.

        Eg. SELECT * FROM my_db.my_table, my_db can be a catalog or schema. If a catalog exists,
        then it would resolve to my_db.main.my_table.

        At the moment, we don't know this, so my_db is treated as a schema.
    """

    # Use sqlglot to parse ast (https://github.com/tobymao/sqlglot/blob/main/posts/ast_primer.md)

    DependencyManager.sqlglot.require(why="SQL parsing")

    from sqlglot import exp, parse
    from sqlglot.errors import OptimizeError
    from sqlglot.optimizer.scope import build_scope

    def get_ref_from_table(table: exp.Table) -> SQLRef | None:
        # The variables might be empty strings, if they are, we set them to None
        try:
            table_name = table.name or None
        except AttributeError:
            # sqlglot may return Table nodes with this=None (e.g. DROP SCHEMA)
            return None
        schema_name = table.db or None
        catalog_name = table.catalog or None

        if table_name is None:
            return None

        # Check if the table name looks like a URL or has a file extension.
        # These are often not actual table references, so we skip them.
        # Note that they can be valid table names, but we skip them to avoid circular deps
        if "://" in table_name or table_name.endswith(COMMON_FILE_EXTENSIONS):
            return None

        return SQLRef(
            table=table_name, schema=schema_name, catalog=catalog_name
        )

    from sqlglot.errors import ParseError

    try:
        with _loggers.suppress_warnings_logs("sqlglot"):
            expression_list = parse(sql_statement, dialect="duckdb")
    except ParseError:
        return set()

    refs: set[SQLRef] = set()

    def is_cte_reference(table: exp.Table) -> bool:
        if table.db or table.catalog:
            return False

        target = (
            table.parent if isinstance(table.parent, exp.Schema) else table
        )
        if (
            isinstance(target.parent, (exp.Insert, exp.Update, exp.Delete))
            and target.parent.this is target
        ):
            return False

        table_name = table.name.lower()
        node: exp.Expr = table
        while parent := node.parent:
            with_clause = (
                parent
                if isinstance(parent, exp.With)
                else parent.args.get("with_")
            )
            if isinstance(with_clause, exp.With) and node is not with_clause:
                for cte in with_clause.expressions:
                    if cte is node and not with_clause.args.get("recursive"):
                        break
                    if cte.alias.lower() == table_name:
                        return True
                    if cte is node:
                        break
            node = parent
        return False

    def _collect_table_refs_excluding_ctes(expression: exp.Expression) -> None:
        for table in expression.find_all(exp.Table):
            if not is_cte_reference(table):
                if ref := get_ref_from_table(table):
                    refs.add(ref)

    for expression in expression_list:
        if expression is None:
            continue

        requires_table_scan = bool(
            expression.find(
                exp.Update,
                exp.Insert,
                exp.Delete,
                exp.Describe,
                exp.Summarize,
                exp.Pivot,
                exp.Analyze,
                exp.Drop,
                exp.TruncateTable,
                exp.Copy,
            )
        )
        if requires_table_scan:
            _collect_table_refs_excluding_ctes(expression)  # type: ignore[arg-type]

        # build_scope only works for select statements.
        # It may raise OptimizeError for valid SQL with duplicate aliases
        # (e.g., "SELECT * FROM (SELECT 1 as x), (SELECT 2 as x)")
        # In that case, fall back to extracting table references directly.
        try:
            if root := build_scope(expression):
                for scope in root.traverse():  # type: ignore
                    for _node, source in scope.selected_sources.values():
                        # SQLGlot can expose DML CTE references as plain tables.
                        if isinstance(source, exp.Table):
                            if requires_table_scan and is_cte_reference(
                                source
                            ):
                                continue
                            if ref := get_ref_from_table(source):
                                refs.add(ref)
        except OptimizeError:
            _collect_table_refs_excluding_ctes(expression)  # type: ignore[arg-type]

    return refs
