# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import re
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

import msgspec

from marimo._dependencies.dependencies import DependencyManager
from marimo._sql.utils import is_duckdb_v2

if TYPE_CHECKING:
    from collections.abc import Callable

    import duckdb


class SqlParseError(msgspec.Struct):
    """
    Represents a single SQL parse error.

    Attributes:
        message (str): Description of the error.
        line (int): Line number where the error occurred (1-based).
        column (int): Column number where the error occurred (0-based).
        severity (Literal["error", "warning"]): Severity of the error.
    """

    message: str
    line: int
    column: int
    severity: Literal["error", "warning"]


class SqlParseResult(msgspec.Struct):
    """
    Result of parsing an SQL query.

    Attributes:
        success (bool): True if parsing succeeded without errors.
        errors (list[SqlParseError]): List of parse errors (empty if success is True).
    """

    success: bool
    errors: list[SqlParseError]


class SqlCatalogCheckResult(msgspec.Struct):
    """
    Result of running validation against the database.
    """

    success: bool
    error_message: str | None


def parse_sql(
    query: str, dialect: str
) -> tuple[SqlParseResult | None, str | None]:
    """Parses an SQL query. Returns syntax errors.
    Does not check for catalog errors (incorrect table names, etc).
    Currently only supports DuckDB.

    Args:
        query (str): The SQL query to parse.
        dialect (str): The dialect of the SQL query.

    Returns:
        tuple[SqlParseResult, str]: SqlParseResult and unexpected errors
    """
    dialect = dialect.strip().lower()

    try:
        if "duckdb" in dialect:
            return _parse_sql_duckdb(query)
        else:
            return None, "Unsupported dialect: " + dialect
    except Exception as e:
        return None, str(e)


class _DuckDBParserDiagnostic(msgspec.Struct):
    exception_message: str
    position: int | str | None = None


class _DuckDBSerializationResult(msgspec.Struct):
    error: bool
    error_message: str | None = None
    position: int | str | None = None


@lru_cache(maxsize=1)
def _duckdb_parser_connection() -> duckdb.DuckDBPyConnection:
    import duckdb

    # Keep parser settings and pending results isolated from notebook cells.
    settings = {"errors_as_json": True} if is_duckdb_v2() else {}
    return duckdb.connect(
        config={"enable_external_access": False, "threads": 1, **settings}
    )


def _duckdb_diagnostic(query: str) -> tuple[str, int] | None:
    """Return a parser message and UTF-8 byte offset for the whole cell."""
    import duckdb

    with _duckdb_parser_connection().cursor() as parser:
        if is_duckdb_v2():
            try:
                parser.extract_statements(query)
            except (
                duckdb.ParserException,
                duckdb.NotImplementedException,
            ) as exc:
                _, _, message = str(exc).partition(": ")
                diagnostic = msgspec.json.decode(
                    message, type=_DuckDBParserDiagnostic
                )
                return diagnostic.exception_message, int(
                    diagnostic.position or 0
                )
            return None

        # DuckDB 1.x extract_statements expands PRAGMAs, which can evaluate
        # expressions and read IMPORT DATABASE files. JSON_SERIALIZE_SQL parses
        # the entire batch before checking which statements it can serialize.
        rows = parser.execute(
            "SELECT JSON_SERIALIZE_SQL(CAST(? AS VARCHAR), "
            "skip_null := true, skip_empty := true, skip_default := true)",
            [query],
        ).fetchall()
        result = msgspec.json.decode(
            rows[0][0], type=_DuckDBSerializationResult
        )
        if (
            not result.error
            or result.error_message
            == "Only SELECT statements can be serialized to json!"
        ):
            return None

        # DuckDB 1.x positions count Unicode code points.
        position = int(result.position or 0)
        return result.error_message or "Syntax error", len(
            query[:position].encode()
        )


def _parse_sql_duckdb(
    query: str,
) -> tuple[SqlParseResult | None, str | None]:
    if not DependencyManager.duckdb.has():
        return None, "DuckDB not installed"

    projected, edits = _project_duckdb_sql(query)
    diagnostic = _duckdb_diagnostic(projected)
    if diagnostic is None:
        return SqlParseResult(success=True, errors=[]), None

    message, position = diagnostic
    if message == "syntax error at end of input":
        prefix = query
    else:
        offset = _source_position(position, edits)
        prefix = query.encode()[:offset].decode(errors="ignore")
    lines = re.split(r"\r\n?|\n", prefix)
    error = SqlParseError(
        message=message,
        line=len(lines),
        column=len(lines[-1].encode("utf-16-le")) // 2,
        severity="error",
    )
    return SqlParseResult(success=False, errors=[error]), None


class _SqlEdit(NamedTuple):
    start: int
    end: int
    replacement: bytes


_NUMERIC_FORMAT = re.compile(rb"[+\- ]?\d*(?:\.\d+)?[bdeEfFgGnxX%]")
_LITERAL_CONTEXT = re.compile(
    rb"(?:interval|attach|database)\b", re.IGNORECASE
)


def _interpolation(
    sql: bytes, offsets: list[int], opening: int, closing: int
) -> _SqlEdit | None:
    start, end = offsets[opening], offsets[closing]
    if closing == opening + 1:
        return None

    # A key followed by a colon could be a struct or a Python format field.
    # Preserve the SQL unless we recognize a numeric format like {n:04d}.
    if sql.startswith(b":", offsets[opening + 2]):
        key, _, spec = sql[start + 1 : end].partition(b":")
        if (
            not key.decode().strip().isidentifier()
            or not _NUMERIC_FORMAT.fullmatch(spec)
        ):
            return None

    literal = opening > 0 and _LITERAL_CONTEXT.match(sql, offsets[opening - 1])
    return _SqlEdit(start, end + 1, b"'_'" if literal else b'"_"')


def _project_duckdb_sql(query: str) -> tuple[str, list[_SqlEdit]]:
    """Project simple Python fields, preserving SQL structs and byte offsets."""
    if "{" not in query:
        return query, []

    import duckdb

    # DuckDB 2 includes comments in the token stream.
    comment = getattr(duckdb.token_type, "comment", None)
    offsets = [pos for pos, kind in duckdb.tokenize(query) if kind != comment]
    sql = query.encode()
    edits: list[_SqlEdit] = []
    openings: list[int] = []
    last_boundary = -1
    skip = -1
    for i, pos in enumerate(offsets):
        if i == skip:
            continue
        if sql.startswith(b"{", pos):
            openings.append(i)
            if sql.startswith(b"{{", pos):
                skip = i + 1
        elif sql.startswith(b";", pos):
            last_boundary = i
        elif sql.startswith(b"}", pos) and openings:
            opening = openings.pop()
            start = offsets[opening]
            if sql.startswith(b"{{", start):
                if sql.startswith(b"}}", pos):
                    skip = i + 1
                    edits.append(_SqlEdit(start, start + 2, b"{"))
                    edits.append(_SqlEdit(pos, pos + 2, b"}"))
            elif opening > last_boundary:
                # Never hide a nested struct or a statement separator.
                if edit := _interpolation(sql, offsets, opening, i):
                    edits.append(edit)
            last_boundary = i

    parts: list[bytes] = []
    cursor = 0
    edits.sort(key=lambda edit: edit.start)
    for start, end, replacement in edits:
        parts.extend((sql[cursor:start], replacement))
        cursor = end
    parts.append(sql[cursor:])
    return b"".join(parts).decode(), edits


def _source_position(position: int, edits: list[_SqlEdit]) -> int:
    offset = 0
    for start, end, replacement in edits:
        projected_start = start + offset
        if position < projected_start:
            break
        if position < projected_start + len(replacement):
            return start
        offset += len(replacement) - (end - start)
    return position - offset


def replace_brackets_with_quotes(sql: str) -> tuple[str, dict[int, int]]:
    """
    Replaces unquoted curly bracket expressions (e.g., {id}) with quoted strings (e.g., '{id}'),
    ignoring brackets already inside single or double quotes.

    Returns the modified SQL and a record mapping the index of each replaced bracket to the
    number of characters added (for offset tracking).

    Args:
        sql (str): The SQL string to process.

    Returns:
        tuple[str, dict[int, int]]: A tuple containing:
            - The modified SQL string
            - A dictionary mapping original bracket positions to the number of characters added (0-based)

    Example:
        replace_brackets_with_quotes("SELECT {id}, '{name}' FROM users")
        # => ("SELECT '{id}', '{name}' FROM users", {7: 2})
    """
    QUOTE_LENGTH = 2  # Length of the added quotes around brackets

    offset_record: dict[int, int] = {}

    # Pattern to match quoted strings or unquoted brackets
    # Groups: 1=double quoted, 2=single quoted, 3=bracket
    pattern = r'("(?:[^"\\]|\\.)*")|(\'(?:[^\'\\]|\\.)*\')|(\{[^}]*\})'

    def replacement_func(match: re.Match[str]) -> str:
        double_quoted = match.group(1)
        single_quoted = match.group(2)
        bracket = match.group(3)

        # If it's a quoted string, return it as-is
        if double_quoted or single_quoted:
            return match.group(0)

        # If it's a bracket, quote it and record the offset
        if bracket:
            offset_record[match.start()] = QUOTE_LENGTH
            return f"'{bracket}'"

        return match.group(0)

    replaced_sql = re.sub(pattern, replacement_func, sql)

    return replaced_sql, offset_record


def format_query_with_globals(
    query: str,
    globals_dict: dict[str, Any],
    missing_key_handler: Callable[[str], str] = lambda key: f"'{key}'",
) -> str:
    """
    Format a query by substituting brace expressions with values from globals_dict.
    Braces inside single-quoted strings (SQL literals) are left untouched.
    Braces inside double-quoted strings (SQL identifiers) are substituted.

    Args:
        query: The SQL query with brace expressions like {var}
        globals_dict: Dictionary mapping variable names to their values
        missing_key_handler: Function to handle missing keys. Defaults to quoting the key.

    Returns:
        The formatted query with substitutions applied

    Example:
        format_query_with_globals("SELECT {col} FROM '{table}'", {"col": "id"})
        # => "SELECT id FROM '{table}'"

        format_query_with_globals("SELECT * FROM '{table}'", {}, lambda key: key.upper())
        # => "SELECT id FROM TABLE"
    """
    # Quick check - if no braces, return as-is
    if "{" not in query or "}" not in query:
        return query

    # Pattern to match single-quoted strings or brace expressions
    # Groups: 1=single quoted string, 2=full brace, 3=brace content (without braces)
    pattern = r"(\'(?:[^\'\\]|\\.)*\')|(\{([^}]*)\})"

    def replacement_func(match: re.Match[str]) -> str:
        raw_query = match.group(0)
        single_quoted = match.group(1)
        has_braces = match.group(2) is not None

        # If it's a single-quoted string, return it as-is
        if single_quoted:
            return raw_query

        if has_braces:
            key = match.group(3)  # The content inside the braces
            if key in globals_dict:
                return str(globals_dict[key])
            return missing_key_handler(key)

        return raw_query

    return re.sub(pattern, replacement_func, query)
