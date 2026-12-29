from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import narwhals.stable.v2 as nw
import pytest

from marimo._dependencies.dependencies import DependencyManager
from marimo._utils.narwhals_utils import (
    NoDataFrameLibraryAvailable,
    as_eager_frame,
    assert_narwhals_series,
    can_narwhalify,
    can_narwhalify_lazyframe,
    collect_and_preserve_type,
    collect_duckdb,
    dataframe_to_csv,
    empty_df,
    is_narwhals_lazyframe,
    is_narwhals_string_type,
    make_lazy,
    try_from_native,
    unwrap_narwhals_dataframe,
    unwrap_py_scalar,
)
from tests._data.mocks import create_dataframes

HAS_DEPS = DependencyManager.polars.has()

if TYPE_CHECKING:
    from narwhals.stable.v2.typing import IntoDataFrame


@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"a": [1, 2, 3], "b": ["x", "y", "z"]},
    ),
)
@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_empty_df(df: IntoDataFrame) -> None:
    empty: Any = empty_df(df)

    # Assert shape is empty
    n_df = nw.from_native(empty)
    if is_narwhals_lazyframe(n_df):
        n_df = n_df.collect()

    assert n_df.shape == (0, 2)


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_assert_narwhals_series():
    import polars as pl

    series = nw.from_native(pl.Series("a", [1, 2, 3]), series_only=True)
    assert_narwhals_series(series)  # Should not raise

    with pytest.raises(ValueError, match="Unsupported series type"):
        assert_narwhals_series(pl.Series("a", [1, 2, 3]))


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_can_narwhalify():
    import polars as pl

    assert can_narwhalify([1, 2, 3]) is False
    assert can_narwhalify({"a": 1, "b": 2}) is False
    assert can_narwhalify(pl.DataFrame({"a": [1, 2, 3]})) is True


@pytest.mark.requires("polars")
def test_try_from_native_preserves_lazy_frames() -> None:
    import polars as pl

    native = pl.LazyFrame({"a": [1]})
    wrapped = try_from_native(native)
    assert isinstance(wrapped, nw.LazyFrame)
    assert wrapped.to_native() is native
    assert try_from_native(native, eager_only=True) is None
    assert try_from_native(wrapped, eager_only=True) is None


def test_can_narwhalify_with_none_module():
    """Test that can_narwhalify handles objects with __module__ = None gracefully.

    This reproduces the issue with SymPy's dynamically created function classes
    which have __module__ = None
    See: https://github.com/marimo-team/marimo/issues/7158
    """

    # Create a class with __module__ = None
    class DynamicClass:
        pass

    obj = DynamicClass()
    obj.__class__.__module__ = None  # type: ignore[misc]

    assert can_narwhalify(obj) is False


@pytest.mark.parametrize(
    "df", create_dataframes({"a": [1, 2], "b": ["x", "y"]})
)
@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_dataframe_to_csv(df: IntoDataFrame) -> None:
    df_wrapped = nw.from_native(df)
    csv = dataframe_to_csv(df_wrapped)
    assert '"a","b"' in csv or "a,b" in csv
    assert '1,"x"' in csv or "1,x" in csv
    assert '2,"y"' in csv or "2,y" in csv


@pytest.mark.parametrize(
    "df", create_dataframes({"a": [1, 2], "b": ["x", "y"]})
)
@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_dataframe_to_csv_with_separator(df: IntoDataFrame) -> None:
    df_wrapped = nw.from_native(df)
    csv = dataframe_to_csv(df_wrapped, separator=";")
    assert "a;b" in csv
    assert "1;x" in csv
    assert "2;y" in csv


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_narwhals_type_checks():
    assert is_narwhals_string_type(nw.String)
    assert is_narwhals_string_type(nw.Categorical)
    assert not is_narwhals_string_type(nw.Int64)


@pytest.mark.parametrize("df", create_dataframes({"a": [1, 2, 3]}))
@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_unwrap_narwhals_dataframe(df: IntoDataFrame) -> None:
    df_wrapped = nw.from_native(df)
    unwrapped = unwrap_narwhals_dataframe(df_wrapped)
    assert type(unwrapped) is type(df)

    # Non-narwhals df should be returned as-is
    assert unwrap_narwhals_dataframe(df) is df


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_unwrap_py_scalar():
    import polars as pl

    # Test basic scalar conversion
    series = nw.from_native(pl.Series("a", [1]), series_only=True)
    assert unwrap_py_scalar(series[0]) == 1

    # Test non-scalar values are returned as-is
    complex_obj = {"a": 1}
    assert unwrap_py_scalar(complex_obj) == complex_obj


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_can_narwhalify_lazyframe():
    import duckdb
    import polars as pl

    # Test with a LazyFrame
    lazy_df = pl.DataFrame({"a": [1, 2, 3]}).lazy()
    assert can_narwhalify_lazyframe(lazy_df) is True

    # Test with a regular DataFrame
    df = pl.DataFrame({"a": [1, 2, 3]})
    assert can_narwhalify_lazyframe(df) is False

    # Test with non-polars objects
    assert can_narwhalify_lazyframe({"a": [1, 2, 3]}) is False
    assert can_narwhalify_lazyframe([1, 2, 3]) is False
    assert can_narwhalify_lazyframe(None) is False

    # Test with duckdb relation
    con = duckdb.connect(":memory:")
    rel = con.sql("SELECT 1")
    assert can_narwhalify_lazyframe(rel) is True


@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"a": [1, 2, 3], "b": ["x", "y", "z"]},
    ),
)
def test_make_lazy_with_all_dataframes(df: IntoDataFrame) -> None:
    """Test make_lazy() with eager dataframes - should collect back to eager."""
    original_type = type(df)
    original_namespace = nw.get_native_namespace(df)

    lazy_df, undo = make_lazy(df)
    assert is_narwhals_lazyframe(lazy_df)

    # Call undo to convert back
    result = undo(lazy_df)

    # The result should be the same type as the original
    assert type(result) is original_type
    assert nw.get_native_namespace(result) == original_namespace

    # Verify data is preserved
    result_nw = nw.from_native(result)
    if is_narwhals_lazyframe(result_nw):
        result_nw = result_nw.collect()

    assert result_nw.shape == (3, 2)
    assert set(result_nw.columns) == {"a", "b"}

    # Call undo on a collected DataFrame
    collected_df = lazy_df.collect()
    result_from_collected = undo(collected_df)
    assert type(result_from_collected) is type(df)


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_undo_preserves_lazy_or_eager_type():
    """Test that the undo callback returns the correct type (eager or lazy) matching the original input."""
    import polars as pl

    df = pl.DataFrame({"a": [1, 2, 3]})
    lazy_df = pl.DataFrame({"a": [1, 2, 3]}).lazy()

    _, undo = make_lazy(df)
    _, undo_lazy = make_lazy(lazy_df)

    assert type(undo(nw.from_native(df))) is pl.DataFrame
    assert type(undo(nw.from_native(lazy_df))) is pl.DataFrame

    assert type(undo_lazy(nw.from_native(df))) is pl.LazyFrame
    assert type(undo_lazy(nw.from_native(lazy_df))) is pl.LazyFrame


@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"a": [1, 2, 3], "b": ["x", "y", "z"]},
    ),
)
def test_collect_and_preserve_type_dataframes(
    df: IntoDataFrame,
) -> None:
    # Get the original backend
    original_namespace = nw.get_native_namespace(df)

    # Convert to narwhals LazyFrame
    lazy_nw = nw.from_native(df).lazy()
    assert is_narwhals_lazyframe(lazy_nw)

    # Collect and get undo function
    collected_df, undo = collect_and_preserve_type(lazy_nw)

    # The collected result should be a narwhals DataFrame
    assert not is_narwhals_lazyframe(collected_df)
    assert collected_df.shape == (3, 2)

    # Call undo to convert back to LazyFrame
    result = undo(collected_df)

    # The result should be a LazyFrame
    assert is_narwhals_lazyframe(result)

    # The result should have the same backend as the original
    result_namespace = nw.get_native_namespace(result.to_native())
    assert result_namespace == original_namespace

    # Verify data is preserved
    result_collected = result.collect()
    assert result_collected.shape == (3, 2)
    assert set(result_collected.columns) == {"a", "b"}


def _duckdb_relation() -> Any:
    import duckdb

    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE t (a INTEGER, b VARCHAR)")
    con.execute("INSERT INTO t VALUES (1, 'x'), (2, 'y')")
    return con.sql("SELECT * FROM t")


def _block_pyarrow() -> Any:
    """Make `import pyarrow` fail, as if PyArrow were not installed."""
    blocked: dict[str, None] = {
        name: None
        for name in list(sys.modules)
        if name == "pyarrow" or name.startswith("pyarrow.")
    }
    blocked["pyarrow"] = None
    return patch.dict(sys.modules, blocked)


@pytest.mark.requires("duckdb", "pyarrow", "polars")
def test_collect_duckdb_prefers_pyarrow() -> None:
    frame = collect_duckdb(_duckdb_relation())
    assert frame.implementation.is_pyarrow()


@pytest.mark.requires("duckdb", "polars")
def test_collect_duckdb_falls_back_to_polars() -> None:
    with (
        _block_pyarrow(),
        patch.object(DependencyManager.pyarrow, "has", return_value=False),
    ):
        frame = collect_duckdb(_duckdb_relation())
    assert frame.implementation.is_polars()
    assert frame.shape == (2, 2)


@pytest.mark.requires("duckdb", "polars")
def test_collect_duckdb_falls_back_to_polars_with_duplicate_columns() -> None:
    import duckdb

    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE t (a INTEGER, b INTEGER)")
    con.execute("INSERT INTO t VALUES (1, 2)")
    relation = con.sql("SELECT a, a, b FROM t")

    with (
        _block_pyarrow(),
        patch.object(DependencyManager.pyarrow, "has", return_value=False),
    ):
        frame = collect_duckdb(relation)
    assert frame.columns == ["a", "a_1", "b"]


@pytest.mark.requires("duckdb", "pandas")
def test_collect_duckdb_falls_back_to_pandas() -> None:
    with (
        _block_pyarrow(),
        patch.object(DependencyManager.pyarrow, "has", return_value=False),
        patch.object(DependencyManager.polars, "has", return_value=False),
    ):
        frame = collect_duckdb(_duckdb_relation())
    assert frame.implementation.is_pandas()


@pytest.mark.requires("duckdb")
def test_collect_duckdb_without_eager_library() -> None:
    with (
        _block_pyarrow(),
        patch.object(DependencyManager.pyarrow, "has", return_value=False),
        patch.object(DependencyManager.polars, "has", return_value=False),
        patch.object(DependencyManager.pandas, "has", return_value=False),
        pytest.raises(NoDataFrameLibraryAvailable),
    ):
        collect_duckdb(_duckdb_relation())


@pytest.mark.requires("duckdb", "polars")
def test_as_eager_frame_collects_duckdb_without_pyarrow() -> None:
    lazy = nw.from_native(_duckdb_relation(), pass_through=False)
    assert is_narwhals_lazyframe(lazy)
    with (
        _block_pyarrow(),
        patch.object(DependencyManager.pyarrow, "has", return_value=False),
    ):
        frame = as_eager_frame(lazy)
    assert frame.implementation.is_polars()


@pytest.mark.requires("duckdb", "polars")
def test_collect_and_preserve_type_duckdb_without_pyarrow() -> None:
    lazy = nw.from_native(_duckdb_relation(), pass_through=False)
    with (
        _block_pyarrow(),
        patch.object(DependencyManager.pyarrow, "has", return_value=False),
    ):
        collected, undo = collect_and_preserve_type(lazy)
        restored = undo(collected)
    assert collected.implementation.is_polars()
    assert is_narwhals_lazyframe(restored)


@pytest.mark.requires("polars")
@pytest.mark.parametrize("lazy", [False, True])
@pytest.mark.parametrize("separator", [",", ";", "\t"])
def test_dataframe_to_csv_decimal_comma(lazy: bool, separator: str) -> None:
    import csv
    import io

    import polars as pl

    frame = pl.DataFrame({"amount": [3.14], "count": [2], "text": ["3.14"]})
    data = frame.lazy() if lazy else frame
    text = dataframe_to_csv(data, separator=separator, decimal_comma=True)
    assert list(csv.reader(io.StringIO(text), delimiter=separator)) == [
        ["amount", "count", "text"],
        ["3,14", "2", "3.14"],
    ]


@pytest.mark.requires("polars", "pyarrow", "pandas")
def test_dataframe_to_csv_decimal_comma_float16() -> None:
    import csv
    import io

    import polars as pl
    import pyarrow as pa

    table = pa.table(
        {
            "half": pa.array([1.5, None], type=pa.float16()),
            "full": [2.5, 3.5],
            "text": ["1.5", "3.5"],
        }
    )
    for frame in (table, table.to_pandas(), pl.from_arrow(table).lazy()):
        text = dataframe_to_csv(frame, decimal_comma=True)
        assert list(csv.reader(io.StringIO(text))) == [
            ["half", "full", "text"],
            ["1,5", "2,5", "1.5"],
            ["", "3,5", "3.5"],
        ]


@pytest.mark.requires("polars", "pyarrow")
def test_dataframe_to_csv_decimal_comma_only_changes_floats() -> None:
    import datetime

    import polars as pl

    frame = pl.DataFrame(
        {
            "amount": [3.5, None],
            "flag": [True, False],
            "moment": [datetime.datetime(2020, 1, 1, 3)] * 2,
        }
    )
    expected = dataframe_to_csv(frame).replace("3.5", '"3,5"')
    assert dataframe_to_csv(frame, decimal_comma=True) == expected
    assert dataframe_to_csv(frame.to_arrow(), decimal_comma=True) == (
        dataframe_to_csv(frame.to_arrow()).replace("3.5", '"3,5"')
    )
