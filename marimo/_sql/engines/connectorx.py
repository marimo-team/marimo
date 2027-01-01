# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import re
import urllib.parse
from typing import TYPE_CHECKING, Any

from marimo import _loggers
from marimo._dependencies.dependencies import DependencyManager
from marimo._sql.engines.types import QueryEngine
from marimo._sql.utils import convert_to_output
from marimo._types.ids import VariableName

LOGGER = _loggers.marimo_logger()

if TYPE_CHECKING:
    import pandas as pd
    import polars as pl
    import pyarrow as pa

# Maps the leading scheme segment (before any '+') to a sqlglot dialect string.
_SCHEME_TO_DIALECT: dict[str, str] = {
    "trino": "trino",
    "postgresql": "postgresql",
    "postgres": "postgresql",
    "redshift": "redshift",
    "mysql": "mysql",
    "mssql": "tsql",
    "oracle": "oracle",
    "bigquery": "bigquery",
    "clickhouse": "clickhouse",
    "sqlite": "sqlite",
}


_CREDENTIAL_PARAM = re.compile(
    r"password|passwd|pwd|token|secret|credential|api[_-]?key|access[_-]?key",
)


def mask_uri(uri: str) -> str:
    """Hide credentials in the authority and query of a connection URI."""
    return _redact_uri(uri)[0]


def _redact_uri(uri: str) -> tuple[str, bool]:
    """Return the display URI and whether driver details must be hidden."""
    try:
        parts = urllib.parse.urlsplit(uri)
    except ValueError:
        return "***", True

    netloc = parts.netloc
    sensitive = parts.password is not None or bool(parts.fragment)
    if parts.password is not None:
        host = netloc.rsplit("@", 1)[1]
        netloc = f"{parts.username or ''}:***@{host}"

    fields = parts.query.split("&")
    for index, field in enumerate(fields):
        key, separator, _ = field.partition("=")
        name = urllib.parse.unquote_plus(key).lower()
        if (
            separator
            and name != "tokenizer"
            and _CREDENTIAL_PARAM.search(name)
        ):
            sensitive = True
            fields[index] = f"{key}=***"

    if not sensitive:
        return uri, False

    query = "&".join(fields)
    if not netloc:
        # urlunsplit would turn sqlite:///path into sqlite:/path.
        base = uri.partition("#")[0].partition("?")[0]
        return (f"{base}?{query}" if query else base), True
    masked = parts._replace(netloc=netloc, query=query, fragment="")
    return masked.geturl(), True


def _detect_dialect(uri: str) -> str:
    """Return the sqlglot dialect string for *uri*'s scheme.

    Trino supports both ``trino://`` and ``trino+https://`` / ``trino+http://``
    — only the part before any ``+`` is used for dialect lookup.
    """
    if "://" not in uri:
        return "sql"
    scheme_part = (
        uri.split("://", maxsplit=1)[0].split("+", maxsplit=1)[0].lower()
    )
    return _SCHEME_TO_DIALECT.get(scheme_part, "sql")


class ConnectorXConnection:
    """Lightweight wrapper around a ConnectorX connection URI.

    Pass an instance to ``mo.sql(engine=...)`` or any marimo SQL cell to run
    queries via ConnectorX instead of SQLAlchemy:

    .. code-block:: python

        import marimo as mo
        from marimo._sql.engines.connectorx import ConnectorXConnection

        conn = ConnectorXConnection("postgresql://user:pass@host:5432/db")
        result = mo.sql("SELECT * FROM my_table LIMIT 100", engine=conn)

    ConnectorX supports PostgreSQL, MySQL, SQLite, Trino, Redshift, BigQuery,
    SQL Server (``mssql``), Oracle, and ClickHouse URIs.  Requires
    ``connectorx>=0.4.6``.
    """

    def __init__(self, uri: str) -> None:
        self._uri = uri

    @property
    def uri(self) -> str:
        """The raw (unmasked) connection URI."""
        return self._uri

    def __repr__(self) -> str:
        return f"ConnectorXConnection({mask_uri(self._uri)!r})"


class ConnectorXEngine(QueryEngine["ConnectorXConnection"]):
    """ConnectorX-backed SQL engine for marimo SQL cells.

    Executes queries via ``connectorx.read_sql(..., return_type="arrow")`` and
    returns results in the format configured by ``sql_output`` (``polars``,
    ``lazy-polars``, ``pandas``, ``native``, or ``auto``).

    Use :class:`ConnectorXConnection` to wrap a URI and pass it to a SQL cell.
    """

    def __init__(
        self,
        connection: ConnectorXConnection,
        engine_name: VariableName | None = None,
    ) -> None:
        super().__init__(connection, engine_name)

    @property
    def source(self) -> str:
        return "connectorx"

    @property
    def dialect(self) -> str:
        return _detect_dialect(self._connection.uri)

    @staticmethod
    def is_compatible(var: Any) -> bool:
        """Return ``True`` only for :class:`ConnectorXConnection` instances.

        Deliberately rejects plain strings so that notebook variables like
        ``url = "postgresql://..."`` used alongside SQLAlchemy engines are
        never captured by this engine.
        """
        return isinstance(var, ConnectorXConnection)

    def execute(self, query: str) -> Any:
        """Execute *query* via ConnectorX and return a DataFrame."""
        DependencyManager.connectorx.require_at_version(
            "to execute SQL queries with ConnectorX",
            min_version="0.4.6",
        )
        DependencyManager.pyarrow.require(
            "to read ConnectorX results as Arrow"
        )
        import connectorx as cx  # type: ignore[import-not-found]

        sql_output_format = self.sql_output_format()

        try:
            table: pa.Table = cx.read_sql(
                self._connection.uri,
                query,
                return_type="arrow",
            )
        except Exception as exc:  # ruff: ignore[catch-exception-or-base-exception]
            # Drivers may echo decoded or reformatted credentials.
            safe_uri, sensitive = _redact_uri(self._connection.uri)
            detail = type(exc).__name__ if sensitive else str(exc)
            raise RuntimeError(
                f"ConnectorX query failed ({safe_uri}): {detail}"
            ) from None

        def to_polars() -> pl.DataFrame | pl.Series:
            import polars as pl

            return pl.from_arrow(table)

        def to_pandas() -> pd.DataFrame:
            return table.to_pandas()

        return convert_to_output(
            sql_output_format=sql_output_format,
            to_polars=to_polars,
            to_pandas=to_pandas,
            to_native=lambda: table,
        )
