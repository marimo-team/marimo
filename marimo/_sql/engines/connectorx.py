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


def mask_uri(uri: str) -> str:
    """Return *uri* with the password replaced by ``'***'``."""
    try:
        parts = urllib.parse.urlsplit(uri)
        if not parts.password:
            return uri
        userinfo = parts.username or ""
        if userinfo:
            userinfo = f"{userinfo}:***"
        host_part = parts.hostname or ""
        if parts.port:
            host_part = f"{host_part}:{parts.port}"
        netloc = f"{userinfo}@{host_part}" if userinfo else host_part
        return urllib.parse.urlunsplit(
            (parts.scheme, netloc, parts.path, parts.query, parts.fragment)
        )
    except Exception:
        # Regex fallback for URIs that urlsplit cannot parse
        return re.sub(r"(://[^:@/]*:)[^@]*(@)", r"\1***\2", uri)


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
        import connectorx as cx

        sql_output_format = self.sql_output_format()

        raw_password: str | None = None
        try:
            raw_password = urllib.parse.urlsplit(self._connection.uri).password
        except Exception:
            pass

        try:
            table: pa.Table = cx.read_sql(
                self._connection.uri,
                query,
                return_type="arrow",
            )
        except Exception as exc:
            msg = str(exc)
            if raw_password:
                msg = msg.replace(raw_password, "***")
                msg = msg.replace(urllib.parse.unquote(raw_password), "***")
            raise RuntimeError(
                f"ConnectorX query failed"
                f" ({mask_uri(self._connection.uri)}): {msg}"
            ) from None

        def to_polars() -> pl.DataFrame:
            import polars as pl

            return pl.from_arrow(table)

        def to_lazy_polars() -> pl.LazyFrame:
            import polars as pl

            return pl.from_arrow(table).lazy()

        def to_pandas() -> pd.DataFrame:
            return table.to_pandas()

        return convert_to_output(
            sql_output_format=sql_output_format,
            to_polars=to_polars,
            to_pandas=to_pandas,
            to_native=lambda: table,
            to_lazy_polars=to_lazy_polars,
        )
