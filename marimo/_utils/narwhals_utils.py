# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import csv
import io
from typing import TYPE_CHECKING, Any, TypeGuard, overload

import narwhals.stable.v2 as nw

from marimo import _loggers
from marimo._dependencies.dependencies import DependencyManager

LOGGER = _loggers.marimo_logger()

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from narwhals.stable.v2.typing import (
        IntoDataFrame,
        IntoFrame,
        IntoLazyFrame,
    )
    from typing_extensions import TypeIs

    FrameSchema = Mapping[str, nw.dtypes.DType]
    WrappedFrame = nw.DataFrame[IntoDataFrame] | nw.LazyFrame[IntoLazyFrame]


@overload
def empty_df(native_df: IntoDataFrame) -> IntoDataFrame: ...


@overload
def empty_df(native_df: IntoLazyFrame) -> IntoLazyFrame: ...


def empty_df(
    native_df: IntoDataFrame | IntoLazyFrame,
) -> IntoDataFrame | IntoLazyFrame:
    """
    Get an empty dataframe with the same schema as the given dataframe.
    """
    df = try_from_native(native_df)
    if df is not None:
        return df.head(0).to_native()
    return native_df


def assert_narwhals_series(series: nw.Series[Any]) -> None:
    """
    Assert that the given series is a valid narwhals series.
    """
    if not isinstance(series, nw.Series):
        raise ValueError(f"Unsupported series type. Got {type(series)}")


def try_from_native(
    obj: Any, *, eager_only: bool = False
) -> WrappedFrame | None:
    """Wrap a supported frame without collecting it."""
    if obj is None:
        return None
    try:
        frame: WrappedFrame = (
            nw.from_native(obj, eager_only=True)
            if eager_only
            else nw.from_native(obj)
        )
    except (TypeError, AttributeError):
        # TypeError: object is not a supported type
        # AttributeError: object has __module__ = None (e.g., SymPy dynamic classes)
        # See: https://github.com/marimo-team/marimo/issues/7158
        return None
    if eager_only and isinstance(frame, nw.LazyFrame):
        return None
    return frame


def can_narwhalify(
    obj: Any, *, eager_only: bool = False
) -> TypeGuard[IntoFrame]:
    return try_from_native(obj, eager_only=eager_only) is not None


def assert_can_narwhalify(obj: Any) -> TypeGuard[IntoFrame]:
    """
    Assert that the given object can be narwhalified.
    """
    nw.from_native(obj)
    return True


def dataframe_to_csv(
    df: IntoFrame, separator: str | None = None, decimal_comma: bool = False
) -> str:
    """
    Convert a dataframe to a CSV string.
    """
    frame = as_eager_frame(nw.from_native(df))
    resolved_separator = separator if separator is not None else ","
    if decimal_comma:
        # Older Polars versions reject selectors that mention Float16.
        floats = {dtype for dtype in frame.schema.values() if dtype.is_float()}
        if floats:
            frame = frame.with_columns(
                nw.selectors.by_dtype(*floats)
                .cast(nw.String)
                .str.replace(".", ",", literal=True)
            )
    if resolved_separator == ",":
        return frame.write_csv()

    # Stable v2 write_csv does not accept a separator.
    buffer = io.StringIO()
    writer = csv.writer(
        buffer, delimiter=resolved_separator, lineterminator="\n"
    )
    writer.writerow(frame.columns)
    writer.writerows(frame.iter_rows())
    return buffer.getvalue()


def is_narwhals_string_type(
    dtype: Any,
) -> TypeGuard[nw.String | nw.Categorical | nw.Enum]:
    """
    Check if the given dtype is string type.
    """
    return bool(
        dtype == nw.String or dtype == nw.Categorical or dtype == nw.Enum
    )


def unwrap_narwhals_dataframe(df: Any) -> Any:
    """
    Unwrap a narwhals dataframe.
    """
    return nw.to_native(df, pass_through=True)


def unwrap_py_scalar(value: Any) -> Any:
    """
    Convert a narwhals value to a python scalar if possible, otherwise return
    the value as is.
    """
    try:
        return nw.to_py_scalar(value)
    except ValueError:
        return value


def can_narwhalify_lazyframe(df: Any) -> TypeGuard[Any]:
    """
    Check if the given object is a narwhals lazyframe.
    """
    try:
        nw_df = nw.from_native(df, pass_through=False, eager_only=False)
        return is_narwhals_lazyframe(nw_df)
    except Exception:
        return False


def is_narwhals_lazyframe(df: Any) -> TypeIs[nw.LazyFrame[Any]]:
    return isinstance(df, nw.LazyFrame)


def is_narwhals_dataframe(df: Any) -> TypeIs[nw.DataFrame[Any]]:
    return isinstance(df, nw.DataFrame)


if TYPE_CHECKING:
    UndoCallback = Callable[[nw.LazyFrame[Any] | nw.DataFrame[Any]], IntoFrame]


def _to_lazyframe(
    df: nw.DataFrame[Any] | nw.LazyFrame[Any],
    original_backend: nw.Implementation,
) -> nw.LazyFrame[Any]:
    if is_narwhals_lazyframe(df):
        return df
    if original_backend is nw.Implementation.UNKNOWN:
        return df.lazy()
    if original_backend.is_duckdb() and not DependencyManager.pyarrow.has():
        # Narwhals converts eager frames to DuckDB through Arrow, which
        # requires PyArrow; keep the eager frame's own lazy backend instead.
        return df.lazy()
    try:
        return df.lazy(backend=original_backend.to_native_namespace())
    except ValueError:
        # Eager backends such as pandas only support the default lazy wrapper.
        return df.lazy()


class NoDataFrameLibraryAvailable(Exception):
    """Raised when a DuckDB relation has no eager library to collect into."""


def collect_duckdb(relation: Any) -> nw.DataFrame[Any]:
    """Materialize a DuckDB relation with an installed eager dataframe library.

    Narwhals collects DuckDB relations to PyArrow by default. Try PyArrow
    first so `to_native()` keeps returning a PyArrow table when it is
    installed, then fall back to Polars and pandas.
    """
    frame = (
        relation
        if is_narwhals_lazyframe(relation)
        else nw.from_native(relation, pass_through=False)
    )
    if DependencyManager.pyarrow.has():
        return frame.collect(backend="pyarrow")
    if DependencyManager.polars.has():
        import polars as pl

        # Narwhals' Polars collector calls `relation.pl()`, which requires
        # PyArrow. Use the Arrow PyCapsule interface instead.
        native = frame.to_native()
        if len(native.columns) != len(set(native.columns)):
            # Polars rejects duplicate column names; projecting lets
            # DuckDB disambiguate them (id, id_1, ...).
            native = native.project("*")
        return nw.from_native(pl.DataFrame(native), pass_through=False)
    if DependencyManager.pandas.has():
        return frame.collect(backend="pandas")
    raise NoDataFrameLibraryAvailable(
        "Collecting a DuckDB relation requires pyarrow, polars, or pandas."
    )


def as_eager_frame(
    df: nw.DataFrame[Any] | nw.LazyFrame[Any],
) -> nw.DataFrame[Any]:
    if isinstance(df, nw.LazyFrame):
        if df.implementation.is_duckdb():
            return collect_duckdb(df)
        return df.collect()
    return df


def make_lazy(
    df: IntoFrame | nw.DataFrame[Any] | nw.LazyFrame[Any],
) -> tuple[nw.LazyFrame[Any], UndoCallback]:
    """
    Convert a dataframe to a lazy narwhals LazyFrame and return an undo callback.

    This utility tracks whether the original dataframe was lazy or eager,
    and provides a callback to convert back to the original type.

    Args:
        df: A dataframe that can be narwhalified (Pandas, Polars, Ibis, etc.)

    Returns:
        A tuple of:
        - nw.LazyFrame: The lazy version of the dataframe
        - undo: A callback that takes a LazyFrame and converts it back to the
          original type (lazy or eager), returning the native dataframe

    Example:
        >>> lazy_df, undo = make_lazy(ibis_table)
        >>> # Do transformations on lazy_df
        >>> result = undo(lazy_df)  # Returns Ibis table (still lazy)
    """
    nw_df = nw.from_native(df, pass_through=False)
    was_lazy = is_narwhals_lazyframe(nw_df)
    original_backend = nw_df.implementation
    lazy_df = nw_df.lazy()

    def undo(result: nw.LazyFrame[Any] | nw.DataFrame[Any]) -> Any:
        """Convert back to the original type (lazy or eager)."""
        if not is_narwhals_dataframe(result) and not is_narwhals_lazyframe(
            result
        ):
            LOGGER.warning(
                "Expected a narwhals DataFrame or LazyFrame, got %s",
                type(result),
            )
            return result

        if was_lazy:
            return _to_lazyframe(result, original_backend).to_native()
        else:
            return as_eager_frame(result).to_native()

    return lazy_df, undo


def collect_and_preserve_type(
    df: nw.LazyFrame[Any],
) -> tuple[
    nw.DataFrame[Any], Callable[[nw.DataFrame[Any]], nw.LazyFrame[Any]]
]:
    """
    Collect a narwhals LazyFrame to DataFrame, preserving the original backend.

    This is useful since when you collect an Ibis or DuckDB dataframe, making them
    lazy does not convert them back to their original backend.
    """
    original_backend = df.implementation

    def undo(result: nw.DataFrame[Any]) -> nw.LazyFrame[Any]:
        """Convert back to the original backend as a LazyFrame."""
        if not is_narwhals_dataframe(result):
            LOGGER.warning(
                "Expected a narwhals DataFrame, got %s", type(result)
            )
            return result.lazy()

        return _to_lazyframe(result, original_backend)

    return as_eager_frame(df), undo
