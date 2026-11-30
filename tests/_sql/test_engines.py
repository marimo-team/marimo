# Copyright 2026 Marimo. All rights reserved.

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from marimo._dependencies.dependencies import DependencyManager
from marimo._sql.engines.clickhouse import ClickhouseEmbedded
from marimo._sql.engines.duckdb import DuckDBEngine
from marimo._sql.engines.sqlalchemy import SQLAlchemyEngine
from marimo._sql.utils import (
    raise_df_import_error,
    sql_type_to_data_type,
    try_convert_to_polars,
)

HAS_DUCKDB = DependencyManager.duckdb.has()
HAS_SQLALCHEMY = DependencyManager.sqlalchemy.has()
HAS_CLICKHOUSE = DependencyManager.chdb.has()
HAS_PANDAS = DependencyManager.pandas.has()
HAS_POLARS = DependencyManager.polars.has()

UNUSED_DB_NAME = "unused_db"


@pytest.mark.requires("duckdb", "sqlalchemy", "pandas")
def test_engine_compatibility() -> None:
    """Test engine compatibility checks."""
    import duckdb
    import sqlalchemy as sa

    mock_duckdb = MagicMock(spec=duckdb.DuckDBPyConnection)
    mock_sqlalchemy = MagicMock(spec=sa.Engine)

    assert DuckDBEngine.is_compatible(mock_duckdb)
    assert not DuckDBEngine.is_compatible(mock_sqlalchemy)
    assert SQLAlchemyEngine.is_compatible(mock_sqlalchemy)
    assert not SQLAlchemyEngine.is_compatible(mock_duckdb)


def test_raise_df_import_error() -> None:
    """Test raise_df_import_error function."""
    with (
        patch(
            "marimo._cli.install_hints.infer_package_manager",
            return_value="poetry",
        ),
        pytest.raises(ModuleNotFoundError) as exc_info,
    ):
        raise_df_import_error("test_pkg")
    assert "poetry add pandas polars" in str(exc_info.value)
    # `name` drives marimo's auto-install, independent of the hint text
    assert exc_info.value.name == "test_pkg"


@pytest.mark.requires("duckdb", "sqlalchemy")
def test_engine_name_initialization() -> None:
    """Test engine name initialization."""
    import duckdb
    import sqlalchemy as sa

    duckdb_conn = duckdb.connect(":memory:")
    sqlite_engine = sa.create_engine("sqlite:///:memory:")

    duck_engine = DuckDBEngine(duckdb_conn, engine_name="my_duck")
    sql_engine = SQLAlchemyEngine(sqlite_engine, engine_name="my_sql")

    assert duck_engine._engine_name == "my_duck"
    assert sql_engine._engine_name == "my_sql"

    # Test default names
    duck_engine_default = DuckDBEngine(duckdb_conn)
    sql_engine_default = SQLAlchemyEngine(sqlite_engine)

    assert duck_engine_default._engine_name is None
    assert sql_engine_default._engine_name is None

    duckdb_conn.close()


@pytest.mark.requires("chdb")
@pytest.mark.skip("chdb is flakey")
def test_clickhouse_engine_name_initialization() -> None:
    """Test ClickhouseEngine engine name initialization."""
    import chdb

    clickhouse_conn = chdb.connect(":memory:")
    engine = ClickhouseEmbedded(clickhouse_conn, engine_name="my_clickhouse")
    assert engine._engine_name == "my_clickhouse"

    clickhouse_engine_default = ClickhouseEmbedded(clickhouse_conn)
    assert clickhouse_engine_default._engine_name is None
    clickhouse_conn.close()


@pytest.mark.requires("duckdb")
def test_duckdb_source_and_dialect() -> None:
    """Test DuckDBEngine source and dialect properties."""
    import duckdb

    duckdb_conn = duckdb.connect(":memory:")
    engine = DuckDBEngine(duckdb_conn)

    assert engine.source == "duckdb"
    assert engine.dialect == "duckdb"

    duckdb_conn.close()


@pytest.mark.requires("sqlalchemy")
def test_sqlalchemy_source_and_dialect() -> None:
    """Test SQLAlchemyEngine source and dialect properties."""
    import sqlalchemy as sa

    # Test with SQLite
    sqlite_engine = sa.create_engine("sqlite:///:memory:")
    engine = SQLAlchemyEngine(sqlite_engine)

    assert engine.source == "sqlalchemy"
    assert engine.dialect == "sqlite"

    # We can test multiple dialects without mocking by creating different engines
    # Test with PostgreSQL dialect using a direct instance
    mock_engine = MagicMock()
    mock_engine.dialect.name = "postgresql"
    pg_engine = SQLAlchemyEngine(mock_engine)
    assert pg_engine.source == "sqlalchemy"
    assert pg_engine.dialect == "postgresql"


@pytest.mark.requires("duckdb")
def test_duckdb_get_current_database_and_schema() -> None:
    """Test DuckDBEngine get_current_database and get_current_schema methods."""
    import duckdb

    duckdb_conn = duckdb.connect(":memory:")
    engine = DuckDBEngine(duckdb_conn)

    # These should return values for an in-memory database
    assert engine.get_default_database() is not None
    assert engine.get_default_schema() is not None

    # Test error handling by closing the connection before calling methods
    duckdb_conn.close()
    assert engine.get_default_database() is None
    assert engine.get_default_schema() is None
    # Connection already closed, no need to close again


@pytest.mark.requires("sqlalchemy")
def test_sqlalchemy_get_databases() -> None:
    """Test SQLAlchemyEngine get_databases method."""
    import sqlalchemy as sa

    # Create a SQLite engine
    sqlite_engine = sa.create_engine("sqlite:///:memory:")

    # Create a test table
    with sqlite_engine.connect() as conn:
        conn.execute(
            sa.text("CREATE TABLE test (id INTEGER PRIMARY KEY, name TEXT)")
        )
        conn.commit()

    engine = SQLAlchemyEngine(sqlite_engine)

    # Test with different include parameters
    databases_minimal = engine.get_databases(
        include_schemas=False,
        include_tables=False,
        include_table_details=False,
    )
    assert len(databases_minimal) > 0
    # SQLite in-memory database name can be ':memory:' or empty depending on the SQLAlchemy version
    assert databases_minimal[0].name in ["", ":memory:"]
    assert databases_minimal[0].dialect == "sqlite"

    # Test with schemas included
    databases_with_schemas = engine.get_databases(
        include_schemas=True, include_tables=False, include_table_details=False
    )
    assert len(databases_with_schemas) > 0
    assert len(databases_with_schemas[0].schemas) > 0

    # Test with tables included
    databases_with_tables = engine.get_databases(
        include_schemas=True, include_tables=True, include_table_details=False
    )
    assert len(databases_with_tables) > 0
    assert len(databases_with_tables[0].schemas) > 0

    # At least one schema should have tables
    has_tables = False
    for schema in databases_with_tables[0].schemas:
        if len(schema.tables) > 0:
            has_tables = True
            break
    assert has_tables

    # Test auto discovery resolution
    assert engine._resolve_should_auto_discover(True) is True
    assert engine._resolve_should_auto_discover(False) is False
    assert (
        engine._resolve_should_auto_discover("auto") is True
    )  # SQLite is cheap discovery


@pytest.mark.requires("sqlalchemy")
def test_sqlalchemy_get_table_details() -> None:
    """Test SQLAlchemyEngine get_table_details method."""
    import sqlalchemy as sa
    from sqlalchemy import Column, Integer, MetaData, String, Table

    # Create a SQLite engine
    sqlite_engine = sa.create_engine("sqlite:///:memory:")

    # Create a test table with schema
    metadata = MetaData()
    Table(
        "test_table",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("name", String),
    )

    metadata.create_all(sqlite_engine)

    engine = SQLAlchemyEngine(sqlite_engine)

    # Get table details
    table_details = engine.get_table_details(
        table_name="test_table",
        schema_name="main",
        database_name=UNUSED_DB_NAME,
    )  # main is default schema in SQLite

    assert table_details is not None
    assert table_details.name == "test_table"
    assert table_details.num_columns == 2
    assert len(table_details.columns) == 2
    assert table_details.primary_keys == ["id"]

    # Test column types
    column_names = [col.name for col in table_details.columns]
    assert "id" in column_names
    assert "name" in column_names


@pytest.mark.requires("duckdb", "pandas", "polars")
def test_duckdb_execute() -> None:
    """Test DuckDBEngine execute method."""
    import duckdb

    duckdb_conn = duckdb.connect(":memory:")
    engine = DuckDBEngine(duckdb_conn)

    # Create a test table
    engine.execute("CREATE TABLE test (id INTEGER, name VARCHAR)")
    engine.execute("INSERT INTO test VALUES (1, 'test1'), (2, 'test2')")

    # Query the table
    result = engine.execute("SELECT * FROM test ORDER BY id")

    # Check result type based on available libraries
    if HAS_POLARS:
        import polars as pl

        assert isinstance(result, pl.DataFrame)
    elif HAS_PANDAS:
        import pandas as pd

        assert isinstance(result, pd.DataFrame)

    # Test with invalid query
    assert engine.execute("") is None

    duckdb_conn.close()


@pytest.mark.requires("duckdb", "polars")
def test_duckdb_execute_in_explain_mode():
    """Test DuckDBEngine execute in explain mode."""
    import duckdb

    duckdb_conn = duckdb.connect(":memory:")
    engine = DuckDBEngine(duckdb_conn)

    # Test with valid query
    result, error = engine.execute_in_explain_mode("SELECT 1, 2")
    assert result is not None
    assert error is None

    # Test with invalid queries
    result, error = engine.execute_in_explain_mode(
        "SELECT * FROM non_existent_table"
    )  # catalog error
    assert result is None
    assert error is not None

    result, error = engine.execute_in_explain_mode("SELECT * FROM ")
    assert result is None
    assert error is not None

    # Test with empty queries
    result, error = engine.execute_in_explain_mode("")
    assert result is None
    assert error is None

    result, error = engine.execute_in_explain_mode("-- SELECT * FROM ")
    assert result is None
    assert error is None

    # Test with braces - substituted from globals
    result, error = engine.execute_in_explain_mode(
        "SELECT {val}", {"val": "1"}
    )
    assert result is not None
    assert error is None

    # Test with braces
    result, error = engine.execute_in_explain_mode("SELECT {missing}", {})
    assert result is not None
    assert error is None

    duckdb_conn.close()


@pytest.mark.requires("duckdb")
@pytest.mark.parametrize("autoload", [True, False])
@pytest.mark.parametrize("error", [None, RuntimeError, KeyboardInterrupt])
def test_duckdb_explain_restores_extension_autoloading(autoload, error):
    import duckdb

    with duckdb.connect() as connection:
        connection.execute(f"SET autoload_known_extensions = {autoload}")
        engine = DuckDBEngine(connection)

        def execute(query: str) -> None:
            assert query == "EXPLAIN SELECT 1"
            assert connection.execute(
                "SELECT current_setting('autoload_known_extensions')"
            ).fetchone() == (False,)
            if error is not None:
                raise error("interrupted validation")

        with patch.object(engine, "execute", side_effect=execute):
            if error is KeyboardInterrupt:
                with pytest.raises(KeyboardInterrupt):
                    engine.execute_in_explain_mode("SELECT 1")
            else:
                assert engine.execute_in_explain_mode("SELECT 1") == (
                    None,
                    "interrupted validation" if error else None,
                )

        assert connection.execute(
            "SELECT current_setting('autoload_known_extensions')"
        ).fetchone() == (autoload,)


@pytest.mark.requires("duckdb")
@pytest.mark.parametrize(
    "query",
    [
        "SELECT 1; INSERT INTO calls VALUES (1)",
        "SELECT 1; LOAD quack; INSERT INTO calls VALUES (1)",
        "EXPLAIN ANALYZE INSERT INTO calls VALUES (1)",
        "/* comment */ EXPLAIN (ANALYZE true) INSERT INTO calls VALUES (1)",
    ],
)
def test_duckdb_validation_refuses_executing_statements(query):
    import duckdb

    with duckdb.connect() as connection:
        connection.execute("CREATE TABLE calls(n INTEGER)")
        result, error = DuckDBEngine(connection).execute_in_explain_mode(query)
        assert result is None
        assert error is not None
        assert connection.execute("SELECT * FROM calls").fetchall() == []


@pytest.mark.requires("duckdb")
@pytest.mark.parametrize("state", ["closed", "locked", "aborted"])
def test_duckdb_validation_returns_setting_errors(state):
    import duckdb

    connection = duckdb.connect()
    try:
        if state == "closed":
            connection.close()
        elif state == "locked":
            connection.execute("SET lock_configuration = true")
        else:
            connection.execute(
                "CREATE TABLE t(n INTEGER PRIMARY KEY); INSERT INTO t VALUES (1)"
            )
            connection.execute("BEGIN")
            with pytest.raises(duckdb.Error):
                connection.execute("INSERT INTO t VALUES (1)")
        result, error = DuckDBEngine(connection).execute_in_explain_mode(
            "SELECT 1"
        )
        assert result is None
        assert error is not None
        assert ":" in error
    finally:
        connection.close()


@pytest.mark.requires("duckdb")
def test_duckdb_validation_explains_missing_extension():
    import duckdb

    with duckdb.connect() as connection:
        result, error = DuckDBEngine(connection).execute_in_explain_mode(
            "SELECT * FROM read_parquet('https://example.invalid/test.parquet')"
        )
        assert result is None
        assert error == (
            "Validation unavailable: This query needs an unloaded extension. "
            "Run the cell or load the extension explicitly first."
        )


@pytest.mark.requires("sqlalchemy", "pandas", "polars")
class TestExecuteExplainModeSQLAlchemy:
    @pytest.fixture
    def engine(self) -> SQLAlchemyEngine:
        import sqlalchemy as sa

        sqlite_engine = sa.create_engine("sqlite:///:memory:")
        engine = SQLAlchemyEngine(sqlite_engine)
        return engine

    def test_sqlalchemy_execute(self, engine: SQLAlchemyEngine) -> None:
        """Test SQLAlchemyEngine execute method."""
        # Create a test table
        engine.execute("CREATE TABLE test (id INTEGER, name TEXT)")
        engine.execute("INSERT INTO test VALUES (1, 'test1'), (2, 'test2')")

        # Query the table
        result = engine.execute("SELECT * FROM test ORDER BY id")

        # Check result type based on available libraries
        if HAS_POLARS:
            import polars as pl

            assert isinstance(result, pl.DataFrame)
        elif HAS_PANDAS:
            import pandas as pd

            assert isinstance(result, pd.DataFrame)

        # Test with a query that doesn't return a result set
        assert engine.execute("PRAGMA journal_mode=WAL") is not None


@pytest.mark.requires("sqlalchemy")
def test_sqlalchemy_execute_in_explain_mode():
    """Test SQLAlchemyEngine execute in explain mode."""
    import sqlalchemy as sa

    sqlite_engine = sa.create_engine("sqlite:///:memory:")
    engine = SQLAlchemyEngine(sqlite_engine)

    # Test with valid query
    result, error = engine.execute_in_explain_mode("SELECT 1, 2", {})
    assert result is not None
    assert error is None

    # Test with invalid queries
    result, error = engine.execute_in_explain_mode(
        "SELECT * FROM non_existent_table",
        {},  # catalog error
    )
    assert result is None
    assert error is not None

    result, error = engine.execute_in_explain_mode("SELECT * FROM ", {})
    assert result is None
    assert error is not None

    # Test with empty queries
    result, error = engine.execute_in_explain_mode("", {})
    assert result is None
    assert error is None

    result, error = engine.execute_in_explain_mode("-- SELECT * FROM ", {})
    assert result is None
    assert error is None

    # Test with braces
    result, error = engine.execute_in_explain_mode("SELECT {1}", {})
    assert result is not None
    assert error is None


def test_sql_type_to_data_type() -> None:
    """Test sql_type_to_data_type function."""
    # Now that the raise statement is removed, we can test directly
    # Test integer types
    for int_type in ["INTEGER", "INT", "BIGINT", "SERIAL"]:
        assert sql_type_to_data_type(int_type) == "integer"

    # Test float types
    for float_type in ["FLOAT", "DOUBLE", "DECIMAL", "NUMERIC"]:
        assert sql_type_to_data_type(float_type) == "number"

    # Test datetime types
    for dt_type in ["TIMESTAMP", "DATETIME"]:
        assert sql_type_to_data_type(dt_type) == "datetime"

    # Test date type
    assert sql_type_to_data_type("DATE") == "date"

    # Test time type
    assert sql_type_to_data_type("TIME") == "time"

    # Test boolean type
    assert sql_type_to_data_type("BOOLEAN") == "boolean"

    # Test string types
    for str_type in ["VARCHAR", "CHAR", "TEXT"]:
        assert sql_type_to_data_type(str_type) == "string"

    # Test unknown type
    assert sql_type_to_data_type("UNKNOWN_TYPE") == "string"


@pytest.mark.requires("sqlalchemy")
def test_sqlalchemy_type_conversion() -> None:
    """Test SQLAlchemyEngine _get_python_type and _get_generic_type methods."""
    import sqlalchemy as sa
    from sqlalchemy import Boolean, Date, DateTime, Float, Integer, String

    sqlite_engine = sa.create_engine("sqlite:///:memory:")
    engine = SQLAlchemyEngine(sqlite_engine)

    # Test with various SQLAlchemy types
    assert engine._get_python_type(Integer()) == "integer"
    assert engine._get_python_type(String()) == "string"
    assert engine._get_python_type(Float()) == "number"
    assert engine._get_python_type(Boolean()) == "boolean"
    assert engine._get_python_type(DateTime()) == "datetime"
    # SQLAlchemy's Date type might be mapped to 'datetime' in some versions
    assert engine._get_python_type(Date()) in ["date", "datetime"]

    # Test with a custom type that raises NotImplementedError
    class CustomType(sa.types.TypeEngine):
        @property
        def python_type(self) -> None:
            raise NotImplementedError("Not implemented")

    assert engine._get_python_type(CustomType()) is None


@pytest.mark.requires("polars", "sqlalchemy")
def test_try_convert_to_polars() -> None:
    """Test try_convert_to_polars function."""
    import polars as pl
    import sqlalchemy as sa

    sqlite_engine = sa.create_engine("sqlite:///:memory:")
    engine = SQLAlchemyEngine(sqlite_engine)

    df, error = try_convert_to_polars(
        query="SELECT 1", connection=engine._connection, lazy=False
    )
    assert isinstance(df, pl.DataFrame)
    assert error is None

    # Lazy frame
    df, error = try_convert_to_polars(
        query="SELECT 1", connection=engine._connection, lazy=True
    )
    assert isinstance(df, pl.LazyFrame)
    assert error is None

    # Polars error
    with patch(
        "polars.read_database",
        side_effect=pl.exceptions.ComputeError("Test error"),
    ):
        df, error = try_convert_to_polars(
            query="SELECT 1", connection=engine._connection, lazy=False
        )
        assert df is None
        assert isinstance(error, pl.exceptions.ComputeError)
        assert str(error) == "Test error"


@pytest.mark.requires("sqlalchemy")
def test_flat_engine_get_schemas_ignores_nested_path() -> None:
    """Flat engines have no nested schemas, so get_schemas returns [] for a
    non-empty schema_path. Engines with nested namespaces (e.g. Iceberg) honour
    it."""
    import sqlalchemy as sa

    engine = SQLAlchemyEngine(sa.create_engine("sqlite:///:memory:"))
    assert (
        engine.get_schemas(
            database="main",
            include_tables=False,
            include_table_details=False,
            schema_path=["nested"],
        )
        == []
    )
