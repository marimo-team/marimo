# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from marimo._dependencies.dependencies import DependencyManager
from marimo._sql.engines.connectorx import (
    ConnectorXConnection,
    ConnectorXEngine,
    _detect_dialect,
    mask_uri,
)

if TYPE_CHECKING:
    from pathlib import Path


# ── mask_uri ──────────────────────────────────────────────────────────────────


class TestMaskUri:
    def test_masks_password(self) -> None:
        assert (
            mask_uri("postgresql://user:SUPER_SECRET_PASS@localhost:5432/db")
            == "postgresql://user:***@localhost:5432/db"
        )

    def test_no_password(self) -> None:
        uri = "postgresql://user@localhost:5432/db"
        assert mask_uri(uri) == uri

    def test_no_auth(self) -> None:
        uri = "sqlite:///path/to/db.sqlite"
        assert mask_uri(uri) == uri

    def test_trino_query_params_preserved(self) -> None:
        uri = "trino+https://alice:secret@trino.example.com:8443/tpch?verify=false"
        masked = mask_uri(uri)
        assert "secret" not in masked
        assert "***" in masked
        assert "verify=false" in masked
        assert "alice" in masked

    @pytest.mark.parametrize(
        ("uri", "expected"),
        [
            (
                "postgresql://db/app?password=p%40ss&sslmode=require",
                "postgresql://db/app?password=***&sslmode=require",
            ),
            (
                (
                    "trino+https://user:pw@[::1]:8443/db?extra_credential.token=a"
                    "&extra_credential.token=b&verify=true"
                ),
                (
                    "trino+https://user:***@[::1]:8443/db?extra_credential.token=***"
                    "&extra_credential.token=***&verify=true"
                ),
            ),
            (
                "postgresql://db/app?Pass%77ord=one&access_token=two",
                "postgresql://db/app?Pass%77ord=***&access_token=***",
            ),
            ("postgresql://user:pw@[invalid/db?password=secret", "***"),
        ],
    )
    def test_mask_connection_credentials(
        self, uri: str, expected: str
    ) -> None:
        connection = ConnectorXConnection(uri)
        assert mask_uri(uri) == expected
        assert repr(connection) == f"ConnectorXConnection({expected!r})"
        assert connection.uri == uri

    def test_unknown_scheme_masks_password(self) -> None:
        uri = "badscheme://user:PASS@host/db"
        masked = mask_uri(uri)
        assert "PASS" not in masked
        assert "***" in masked


# ── _detect_dialect ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("postgresql://user:pass@localhost/db", "postgresql"),
        ("postgres://user:pass@localhost/db", "postgresql"),
        ("mysql://user:pass@localhost/db", "mysql"),
        ("sqlite:///path/to/db.sqlite", "sqlite"),
        ("redshift://user:pass@host:5439/db", "redshift"),
        ("mssql://sa:pass@localhost/db", "tsql"),
        ("oracle://user:pass@host:1521/xe", "oracle"),
        ("bigquery://project/dataset", "bigquery"),
        ("clickhouse://user:pass@localhost/db", "clickhouse"),
        ("trino+https://user:pass@host:8443/catalog", "trino"),
        ("trino+http://localhost:8080/tpch", "trino"),
        ("trino://user:pass@host:8080/catalog", "trino"),
        ("unknown://host/db", "sql"),
    ],
)
def test_detect_dialect(uri: str, expected: str) -> None:
    assert _detect_dialect(uri) == expected


# ── ConnectorXConnection ──────────────────────────────────────────────────────


class TestConnectorXConnection:
    def test_stores_uri(self) -> None:
        uri = "postgresql://user:pass@localhost/db"
        conn = ConnectorXConnection(uri)
        assert conn.uri == uri

    def test_repr_masks_password(self) -> None:
        conn = ConnectorXConnection(
            "postgresql://user:SUPER_SECRET_PASS@localhost/db"
        )
        assert "SUPER_SECRET_PASS" not in repr(conn)
        assert "***" in repr(conn)


# ── ConnectorXEngine — basic properties ───────────────────────────────────────


class TestConnectorXEngineBasic:
    def test_source(self) -> None:
        engine = ConnectorXEngine(ConnectorXConnection("sqlite:///db.sqlite"))
        assert engine.source == "connectorx"

    def test_dialect_postgresql(self) -> None:
        engine = ConnectorXEngine(
            ConnectorXConnection("postgresql://user:pass@localhost/db"),
            engine_name="my_conn",
        )
        assert engine.dialect == "postgresql"
        assert engine._engine_name == "my_conn"

    def test_is_compatible_accepts_connection(self) -> None:
        conn = ConnectorXConnection("sqlite:///db.sqlite")
        assert ConnectorXEngine.is_compatible(conn)

    def test_is_compatible_rejects_plain_string(self) -> None:
        # Plain string URIs must NEVER be matched — avoids SQLAlchemy conflicts
        assert not ConnectorXEngine.is_compatible(
            "postgresql://user:pass@localhost/db"
        )

    def test_is_compatible_rejects_mock(self) -> None:
        assert not ConnectorXEngine.is_compatible(MagicMock())

    def test_is_compatible_rejects_none(self) -> None:
        assert not ConnectorXEngine.is_compatible(None)

    def test_is_compatible_rejects_dict(self) -> None:
        assert not ConnectorXEngine.is_compatible({"uri": "sqlite:///"})


# ── SQLAlchemy non-regression ─────────────────────────────────────────────────


@pytest.mark.requires("sqlalchemy")
def test_sqlalchemy_string_uri_not_captured_by_connectorx() -> None:
    """A plain string URL variable must NOT be claimed by ConnectorXEngine.

    This guards against the case where a user has both:
        url = "postgresql://..."          <- plain string
        engine = sqlalchemy.create_engine(url)

    ConnectorXEngine.is_compatible must return False for the string so that
    the SQLAlchemy engine retains exclusive ownership.
    """
    plain_string = "postgresql://user:pass@localhost:5432/mydb"
    assert not ConnectorXEngine.is_compatible(plain_string)

    import sqlalchemy as sa

    from marimo._sql.engines.sqlalchemy import SQLAlchemyEngine

    sa_engine = sa.create_engine("sqlite:///:memory:")
    assert SQLAlchemyEngine.is_compatible(sa_engine)
    assert not ConnectorXEngine.is_compatible(sa_engine)


# ── Missing dependency ────────────────────────────────────────────────────────


def test_missing_connectorx_raises() -> None:
    """When connectorx is absent, execute() raises ModuleNotFoundError."""
    engine = ConnectorXEngine(ConnectorXConnection("sqlite:///db.sqlite"))

    with (
        patch.object(DependencyManager.connectorx, "has", return_value=False),
        pytest.raises(ModuleNotFoundError),
    ):
        engine.execute("SELECT 1")


# ── Credential masking on execute error ───────────────────────────────────────


@pytest.mark.requires("connectorx", "pyarrow")
def test_credential_masking_on_error() -> None:
    """Password must not appear in any raised RuntimeError message."""
    engine = ConnectorXEngine(
        ConnectorXConnection(
            "postgresql://user:SUPER_SECRET_PASS@nonexistent:5432/db"
        )
    )

    with (
        patch(
            "connectorx.read_sql",
            side_effect=RuntimeError(
                "auth error: password=SUPER_SECRET_PASS rejected"
            ),
        ),
        pytest.raises(RuntimeError) as exc_info,
    ):
        engine.execute("SELECT 1")

    error_text = str(exc_info.value)
    assert "SUPER_SECRET_PASS" not in error_text
    assert "***" in error_text


@pytest.mark.requires("connectorx", "pyarrow")
def test_credential_masking_url_encoded() -> None:
    """URL-decoded password must also be redacted from error messages."""
    engine = ConnectorXEngine(
        ConnectorXConnection("postgresql://user:p%40ss@nonexistent:5432/db")
    )

    with (
        patch(
            "connectorx.read_sql",
            side_effect=RuntimeError("auth error: password=p@ss rejected"),
        ),
        pytest.raises(RuntimeError) as exc_info,
    ):
        engine.execute("SELECT 1")

    assert "p@ss" not in str(exc_info.value)
    assert "***" in str(exc_info.value)


@pytest.mark.requires("connectorx", "pyarrow")
@pytest.mark.parametrize(
    "uri",
    [
        "trino+https://host/db?extra_credential.token=a%2Bb&verify=true",
        (
            "trino+https://user:secret@host/db?extra_credential.token=a%2Bb"
            "&password=secret+phrase&verify=true"
        ),
    ],
)
def test_query_credentials_redacted_on_error(uri: str) -> None:
    engine = ConnectorXEngine(ConnectorXConnection(uri))
    with (
        patch(
            "connectorx.read_sql",
            side_effect=RuntimeError(
                f"authentication failed for {uri}: a+b secret phrase"
            ),
        ) as read_sql,
        pytest.raises(RuntimeError) as exc_info,
    ):
        engine.execute("SELECT 1")

    read_sql.assert_called_once_with(uri, "SELECT 1", return_type="arrow")
    message = str(exc_info.value)
    assert "verify=true" in message
    for value in ("secret", "phrase", "a%2Bb", "a+b"):
        assert value not in message


@pytest.mark.requires("connectorx", "pyarrow")
@pytest.mark.parametrize(
    "uri", ["POSTGRESQL://host/db", "postgresql://host/db?tokenizer=basic"]
)
def test_preserve_driver_detail_without_credentials(uri: str) -> None:
    engine = ConnectorXEngine(ConnectorXConnection(uri))
    with (
        patch(
            "connectorx.read_sql", side_effect=RuntimeError("missing column")
        ),
        pytest.raises(RuntimeError, match="missing column"),
    ):
        engine.execute("SELECT 1")


# ── Trino URI pass-through ────────────────────────────────────────────────────


@pytest.mark.requires("connectorx", "pyarrow", "polars")
def test_trino_uri_passthrough() -> None:
    """Trino URI is passed intact to connectorx.read_sql with return_type='arrow'."""
    import polars as pl
    import pyarrow as pa

    trino_uri = (
        "trino+https://alice:secret@trino.example.com:8443/tpch?verify=false"
    )
    engine = ConnectorXEngine(
        ConnectorXConnection(trino_uri), engine_name="trino_conn"
    )

    assert engine.dialect == "trino"
    assert "secret" not in repr(engine._connection)

    mock_table = pa.table({"col": [1]})

    with (
        patch("connectorx.read_sql", return_value=mock_table) as mock_cx,
        patch(
            "marimo._sql.engines.types.get_configured_sql_output_format",
            return_value="polars",
        ),
    ):
        result = engine.execute("SELECT 1")

    mock_cx.assert_called_once_with(trino_uri, "SELECT 1", return_type="arrow")
    assert isinstance(result, pl.DataFrame)
    assert len(result) == 1


# ── SQLite end-to-end fixtures ────────────────────────────────────────────────


@pytest.fixture
def sqlite_engine(tmp_path: Path) -> ConnectorXEngine:
    """Real SQLite DB with 3 rows; returned as a ConnectorXEngine."""
    db_path = tmp_path / "test.db"
    con = sqlite3.connect(str(db_path))
    con.execute("CREATE TABLE products (id INTEGER, name TEXT, price REAL)")
    con.executemany(
        "INSERT INTO products VALUES (?, ?, ?)",
        [(1, "apple", 1.5), (2, "banana", 0.75), (3, "cherry", 2.0)],
    )
    con.commit()
    con.close()
    return ConnectorXEngine(
        ConnectorXConnection(f"sqlite:///{db_path}"),
        engine_name="test_sqlite",
    )


# ── End-to-end: polars output ─────────────────────────────────────────────────


@pytest.mark.requires("connectorx", "pyarrow", "polars")
def test_execute_polars(sqlite_engine: ConnectorXEngine) -> None:
    import polars as pl

    with patch(
        "marimo._sql.engines.types.get_configured_sql_output_format",
        return_value="polars",
    ):
        result = sqlite_engine.execute("SELECT * FROM products ORDER BY id")

    assert isinstance(result, pl.DataFrame)
    assert len(result) == 3
    assert result.columns == ["id", "name", "price"]
    assert result["name"].to_list() == ["apple", "banana", "cherry"]


# ── End-to-end: lazy-polars output ───────────────────────────────────────────


@pytest.mark.requires("connectorx", "pyarrow", "polars")
def test_execute_lazy_polars(sqlite_engine: ConnectorXEngine) -> None:
    import polars as pl

    with patch(
        "marimo._sql.engines.types.get_configured_sql_output_format",
        return_value="lazy-polars",
    ):
        result = sqlite_engine.execute("SELECT * FROM products ORDER BY id")

    assert isinstance(result, pl.LazyFrame)
    assert len(result.collect()) == 3


# ── End-to-end: pandas output ────────────────────────────────────────────────


@pytest.mark.requires("connectorx", "pyarrow", "pandas")
def test_execute_pandas(sqlite_engine: ConnectorXEngine) -> None:
    import pandas as pd

    with patch(
        "marimo._sql.engines.types.get_configured_sql_output_format",
        return_value="pandas",
    ):
        result = sqlite_engine.execute("SELECT * FROM products ORDER BY id")

    assert isinstance(result, pd.DataFrame)
    assert len(result) == 3
    assert list(result.columns) == ["id", "name", "price"]


# ── End-to-end: native (pyarrow) output ──────────────────────────────────────


@pytest.mark.requires("connectorx", "pyarrow")
def test_execute_native(sqlite_engine: ConnectorXEngine) -> None:
    import pyarrow as pa

    with patch(
        "marimo._sql.engines.types.get_configured_sql_output_format",
        return_value="native",
    ):
        result = sqlite_engine.execute("SELECT * FROM products ORDER BY id")

    assert isinstance(result, pa.Table)
    assert len(result) == 3


# ── End-to-end: auto output (prefers polars) ─────────────────────────────────


@pytest.mark.requires("connectorx", "pyarrow", "polars")
def test_execute_auto_prefers_polars(sqlite_engine: ConnectorXEngine) -> None:
    import polars as pl

    with patch(
        "marimo._sql.engines.types.get_configured_sql_output_format",
        return_value="auto",
    ):
        result = sqlite_engine.execute("SELECT * FROM products ORDER BY id")

    assert isinstance(result, pl.DataFrame)
    assert len(result) == 3


# ── Arrow return_type assertion ───────────────────────────────────────────────


@pytest.mark.requires("connectorx", "pyarrow", "polars")
def test_execute_always_uses_arrow_return_type(
    sqlite_engine: ConnectorXEngine,
) -> None:
    """connectorx.read_sql must be called with return_type='arrow', never 'arrow2'."""
    import pyarrow as pa

    mock_table = pa.table({"id": [1], "name": ["apple"], "price": [1.5]})

    with (
        patch("connectorx.read_sql", return_value=mock_table) as mock_cx,
        patch(
            "marimo._sql.engines.types.get_configured_sql_output_format",
            return_value="polars",
        ),
    ):
        sqlite_engine.execute("SELECT * FROM products LIMIT 1")

    assert mock_cx.call_args.kwargs["return_type"] == "arrow"
