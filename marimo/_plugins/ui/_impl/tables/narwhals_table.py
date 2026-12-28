# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import datetime
import functools
import io
import json
import math
import uuid
from enum import Enum
from functools import cached_property
from typing import TYPE_CHECKING, Any, Literal

import msgspec
import narwhals.stable.v2 as nw
from narwhals.stable.v2.typing import IntoDataFrameT, IntoLazyFrameT

from marimo import _loggers
from marimo._data.models import BinValue, ColumnStats, ExternalDataType
from marimo._dependencies.dependencies import DependencyManager
from marimo._output.data.data import sanitize_json_bigint
from marimo._plugins.ui._impl.tables.format import (
    FormatMapping,
    format_value,
)
from marimo._plugins.ui._impl.tables.geometry import (
    GeometryColumnInfo,
    find_geometry_columns,
    format_geometry_cell,
)
from marimo._plugins.ui._impl.tables.selection import INDEX_COLUMN_NAME
from marimo._plugins.ui._impl.tables.table_manager import (
    ColumnName,
    FieldType,
    FieldTypes,
    TableCell,
    TableCoordinate,
    TableManager,
    regex_literal,
)
from marimo._sql.sql_quoting import quote_sql_identifier
from marimo._utils.narwhals_utils import (
    as_eager_frame,
    can_narwhalify,
    dataframe_to_csv,
    is_narwhals_lazyframe,
    is_narwhals_string_type,
    unwrap_py_scalar,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from marimo._plugins.ui._impl.table import SortArgs
    from marimo._utils.narwhals_utils import FrameSchema

LOGGER = _loggers.marimo_logger()

# Standardize this across libraries
# It should match the table value as closely as possible
NAN_VALUE = "NaN"
POSITIVE_INF = str(float("inf"))
NEGATIVE_INF = str(float("-inf"))

# Nested cell values stay unsearchable, matching typed List/Struct columns.
_NESTED_OBJECT_TYPES = (list, tuple, dict, set, frozenset)


def _is_nested_object_value(value: object) -> bool:
    if isinstance(value, _NESTED_OBJECT_TYPES):
        return True
    value_type = type(value)
    return (
        value_type.__name__ == "ndarray"
        and value_type.__module__.startswith("numpy")
    )


def _is_missing_pandas_object_value(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    value_type = type(value)
    return value_type.__module__.startswith("pandas") and (
        value_type.__name__ in {"NAType", "NaTType"}
    )


def _null_nested_pandas_object_value(value: object) -> object:
    # Nested cells become null so a later string cast cannot match their repr.
    if _is_nested_object_value(value):
        return None
    return value


def _searchable_pandas_object_value(value: object) -> object:
    # Nested and missing cells become null so a later string cast cannot
    # match their repr, while scalar values in the same column stay intact.
    if _is_nested_object_value(value) or _is_missing_pandas_object_value(
        value
    ):
        return None
    return value


def _duckdb_snapshot_needs_text(dtype: Any) -> bool:
    if dtype.id in {"time with time zone", "bit", "uhugeint"}:
        return True
    if dtype.id in {"list", "struct", "map", "array"}:
        return any(
            _duckdb_snapshot_needs_text(child)
            for name, child in dtype.children
            if name != "size"
        )
    return False


def _snapshot_duckdb_relation(relation: Any) -> tuple[Any, int]:
    """Bind one portable copy back to the source connection's native types."""
    expressions = []
    restored = []
    for name, dtype in zip(relation.columns, relation.types, strict=True):
        quoted = quote_sql_identifier(name, dialect="duckdb")
        is_geometry = str(dtype).startswith("GEOMETRY")
        if is_geometry:
            expressions.append(f"ST_AsWKB({quoted})::BLOB AS {quoted}")
        elif _duckdb_snapshot_needs_text(dtype):
            # Arrow cannot round-trip these native values without data loss.
            expressions.append(f"{quoted}::VARCHAR AS {quoted}")
        else:
            expressions.append(quoted)
        value = f"ST_GeomFromWKB({quoted})" if is_geometry else quoted
        restored.append(f"{value}::{dtype} AS {quoted}")
    table = relation.project(", ".join(expressions)).to_arrow_table()
    suffix = uuid.uuid4().hex
    data_name = f"__marimo_selection_data_{suffix}"
    view = f"__marimo_selection_source_{suffix}"
    # DuckDB captures the Arrow object through its Python replacement scan.
    # A unique binding avoids shadowing a table in the user's connection.
    globals()[data_name] = table
    try:
        snapshot = relation.query(
            view, f"SELECT {', '.join(restored)} FROM {data_name}"
        )
    finally:
        globals().pop(data_name)
        relation.query(view, f"DROP VIEW IF EXISTS {view}")
    return snapshot, table.num_rows


def _histogram(values: nw.Series[Any], num_bins: int) -> list[BinValue]:
    """Count right-closed bins, including the minimum in the first bin."""
    if num_bins <= 0:
        return []
    if values.dtype.is_float():
        values = values.filter(values.is_finite())
    else:
        values = values.drop_nulls()
    if not len(values):
        return []

    integer = values.dtype.is_integer()
    scalar = int if integer else float
    low = scalar(values.min())
    high = scalar(values.max())
    if low == high:
        return [BinValue(low, high, len(values))]

    # Multiply a fixed width to keep rounding consistent at bin boundaries.
    width = (high - low) / num_bins
    bins = []
    start = low
    previous = 0
    for index in range(1, num_bins):
        if integer:
            # Compare integer values exactly, even above 2**53.
            whole, remainder = divmod((high - low) * index, num_bins)
            bound = low + whole
            end = bound + remainder / num_bins if remainder else bound
            # Resetting a rounded-up edge to bound can reverse the interval.
            if end >= bound + 1:
                end = math.nextafter(bound + 1, -math.inf)
            end = max(bound, end)
        elif width == 0:
            # Divide last when a single bin width underflows.
            end = bound = low + (high - low) * index / num_bins
        elif not math.isfinite(width):
            # Subtracting finite extrema of opposite signs can overflow.
            end = low * ((num_bins - index) / num_bins) + high * (
                index / num_bins
            )
            bound = end
        else:
            end = bound = min(high, low + width * index)
        cumulative = int((values <= bound).sum())
        bins.append(BinValue(start, end, cumulative - previous))
        start = end
        previous = cumulative
    bins.append(BinValue(start, high, len(values) - previous))
    return bins


class NarwhalsTableManager(
    TableManager[nw.DataFrame[IntoDataFrameT] | nw.LazyFrame[IntoLazyFrameT]]
):
    type = "narwhals"

    @staticmethod
    def from_dataframe(
        data: IntoDataFrameT | IntoLazyFrameT,
    ) -> NarwhalsTableManager[IntoDataFrameT, IntoLazyFrameT]:
        return NarwhalsTableManager(nw.from_native(data, pass_through=False))

    @cached_property
    def _collected_frame(self) -> nw.DataFrame[Any]:
        return as_eager_frame(self.data)

    def as_frame(self) -> nw.DataFrame[Any]:
        return self._collected_frame

    def as_lazy_frame(self) -> nw.LazyFrame[Any]:
        if is_narwhals_lazyframe(self.data):
            return self.data
        return self.data.lazy()

    def with_new_data(
        self, data: nw.DataFrame[Any] | nw.LazyFrame[Any]
    ) -> TableManager[Any]:
        if type(self) is NarwhalsTableManager:
            return NarwhalsTableManager(data)
        # If this call comes from a subclass, we need to call the constructor
        # of the subclass with the native data.
        return self.__class__(data.to_native())

    def to_arrow_ipc(self) -> bytes:
        if not self.data.implementation.is_pyarrow():
            raise NotImplementedError("Arrow format not supported")
        if not DependencyManager.pyarrow.has():
            raise NotImplementedError(
                "pyarrow is required for Arrow serialization"
            )

        import pyarrow as pa

        table = self.as_frame().to_arrow()
        out = io.BytesIO()
        options = pa.ipc.IpcWriteOptions(unify_dictionaries=True)
        # Embedded column charts identify Arrow by the IPC file signature.
        with pa.ipc.new_file(out, table.schema, options=options) as writer:
            writer.write_table(table)
        return out.getvalue()

    def to_csv_str(
        self,
        format_mapping: FormatMapping | None = None,
        separator: str | None = None,
        decimal_comma: bool = False,
    ) -> str:
        _data = self.apply_formatting(format_mapping).as_frame()
        return dataframe_to_csv(
            _data, separator=separator, decimal_comma=decimal_comma
        )

    def to_json_str(
        self,
        format_mapping: FormatMapping | None = None,
        strict_json: bool = False,
        ensure_ascii: bool = True,
    ) -> str:
        del strict_json
        formatted_manager = self.apply_formatting(format_mapping)
        frame = formatted_manager.as_frame()
        rows = frame.rows(named=True)
        geometry_columns = formatted_manager._geometry_columns
        if geometry_columns:
            rows = [
                {
                    col: (
                        format_geometry_cell(
                            value, geometry_columns[col].encoding
                        )
                        if col in geometry_columns
                        else value
                    )
                    for col, value in row.items()
                }
                for row in rows
            ]
        return sanitize_json_bigint(rows, ensure_ascii=ensure_ascii)

    def to_parquet(self) -> bytes:
        stream = io.BytesIO()
        self.as_frame().write_parquet(stream)
        return stream.getvalue()

    def apply_formatting(
        self, format_mapping: FormatMapping | None
    ) -> NarwhalsTableManager[IntoDataFrameT, IntoLazyFrameT]:
        if not format_mapping:
            return self

        frame = self.as_frame()
        for col in frame.columns:
            if col not in format_mapping or col in self._geometry_columns:
                continue
            formatted = [
                format_value(col, x, format_mapping)
                for x in frame.get_column(col).to_list()
            ]
            series = nw.new_series(
                col, formatted, backend=frame.implementation
            )
            frame = frame.with_columns(series.alias(col))
        return NarwhalsTableManager(frame)

    def supports_filters(self) -> bool:
        return True

    def select_rows(
        self, indices: list[int]
    ) -> TableManager[IntoDataFrameT | IntoLazyFrameT]:
        if not indices:
            return self.with_new_data(self.data.head(0))

        # Prefer the index column for selections
        if INDEX_COLUMN_NAME in self.nw_schema:
            # Drop the index column before returning
            return self.with_new_data(
                self.data.filter(nw.col(INDEX_COLUMN_NAME).is_in(indices))
            )

        if self.data.implementation.is_duckdb() and self._geometry_columns:
            relation: Any = self.data.to_native()
            if min(indices) < 0:
                raise IndexError("Row index out of bounds")
            index_name = "__marimo_export_row"
            occupied = {name.casefold() for name in relation.columns}
            while index_name.casefold() in occupied:
                index_name += "_"
            quoted_index = quote_sql_identifier(index_name, dialect="duckdb")
            columns = ", ".join(
                quote_sql_identifier(name, dialect="duckdb")
                for name in relation.columns
            )
            indexed = relation.project(
                f"{columns}, row_number() OVER () - 1 AS {quoted_index}"
            )
            requested_index = index_name + "_requested"
            while requested_index.casefold() in occupied:
                requested_index += "_"
            requested_order = index_name + "_order"
            while requested_order.casefold() in occupied:
                requested_order += "_"
            quoted_requested_index = quote_sql_identifier(
                requested_index, dialect="duckdb"
            )
            quoted_requested_order = quote_sql_identifier(
                requested_order, dialect="duckdb"
            )
            indexed, row_count = _snapshot_duckdb_relation(indexed)
            if max(indices) >= row_count:
                raise IndexError("Row index out of bounds")
            view = f"__marimo_selection_indexes_{uuid.uuid4().hex}"
            try:
                requested = relation.query(
                    view,
                    f"SELECT * FROM unnest([{', '.join(str(int(i)) for i in indices)}]) "
                    f"WITH ORDINALITY AS selected({quoted_requested_index}, {quoted_requested_order})",
                )
            finally:
                relation.query(view, f"DROP VIEW IF EXISTS {view}")
            selected = (
                indexed.set_alias("source")
                .join(
                    requested.set_alias("selected"),
                    f"source.{quoted_index} = selected.{quoted_requested_index}",
                )
                .order(quoted_requested_order)
                .project(columns)
            )
            return self.with_new_data(
                nw.from_native(selected, pass_through=False)
            )

        df = self.as_frame()
        return self.with_new_data(df[indices])

    def select_columns(self, columns: list[str]) -> TableManager[Any]:
        if self.data.implementation.is_duckdb() and self._geometry_columns:
            relation: Any = self.data.to_native()
            return self.with_new_data(
                nw.from_native(
                    relation.project(
                        ", ".join(
                            quote_sql_identifier(name, dialect="duckdb")
                            for name in columns
                        )
                    ),
                    pass_through=False,
                )
            )
        return self.with_new_data(self.data.select(columns))

    def select_cells(self, cells: list[TableCoordinate]) -> list[TableCell]:
        if not cells:
            return []

        df = self.as_frame()
        if INDEX_COLUMN_NAME in df.columns:
            selection: list[TableCell] = []
            for row, col in cells:
                filtered: nw.DataFrame[Any] = df.filter(
                    nw.col(INDEX_COLUMN_NAME) == int(row)
                )
                if filtered.is_empty():
                    continue

                selection.append(
                    TableCell(row, col, filtered.get_column(col)[0])
                )

            return selection
        else:
            return [
                TableCell(row, col, df.item(row=int(row), column=col))
                for row, col in cells
            ]

    def drop_columns(self, columns: list[str]) -> TableManager[Any]:
        if self.data.implementation.is_duckdb() and self._geometry_columns:
            if not set(columns).intersection(self.data.columns):
                return self
            return self.select_columns(
                [name for name in self.data.columns if name not in columns]
            )
        return self.with_new_data(self.data.drop(columns, strict=False))

    def get_row_headers(self) -> FieldTypes:
        return []

    @functools.lru_cache(maxsize=5)  # noqa: B019
    def calculate_top_k_rows(
        self, column: ColumnName, k: int
    ) -> list[tuple[Any, int]]:
        if column not in self.get_column_names():
            raise ValueError(f"Column {column} not found in table.")
        if column in self._geometry_columns:
            return []

        frame = self.as_lazy_frame()
        count_column = nw.generate_temporary_column_name(8, self.nw_schema)

        def _calculate_top_k_rows(
            df: nw.DataFrame[Any] | nw.LazyFrame[Any],
        ) -> nw.DataFrame[Any]:
            result = (
                df.group_by(column)
                .agg(nw.len().alias(count_column))
                .sort(
                    [count_column, column],
                    descending=[True, False],
                    nulls_last=False,
                )
                .head(k)
            )
            if is_narwhals_lazyframe(result):
                return result.collect()
            return result

        # For pandas, dicts and lists are unhashable, and thus cannot be grouped_by
        # so we convert them to strings
        if self.data.implementation.is_pandas():
            import pandas as pd

            df = self.data.to_native()
            if (
                isinstance(df, pd.DataFrame)
                and not df.empty
                and isinstance(df[column].iloc[0], (list, dict))
            ):
                str_data = self.data.select(self.data[column].cast(nw.String))
                result = _calculate_top_k_rows(str_data)
                str_to_val = {str(val): val for val in df[column]}

                # Map back to the original values
                return [
                    (
                        str_to_val.get(unwrap_py_scalar(row[0])),
                        int(unwrap_py_scalar(row[1])),
                    )
                    for row in result.rows()
                ]

        result = _calculate_top_k_rows(frame)
        value_counts: list[tuple[Any, int]] = []
        col_dtype = self.data.collect_schema()[column]

        # NaNs and Infs serialize to null, which isn't distinguishable from
        # normal nulls, so we replace them with string tokens — but only for
        # float columns where NaN/Inf are meaningful distinct values.
        # For non-float columns (e.g. strings), NaN is just pandas' missing
        # value sentinel and should stay as None.
        is_float_col = col_dtype.is_float()
        for row in result.rows():
            value = unwrap_py_scalar(row[0])
            count = int(unwrap_py_scalar(row[1]))
            if isinstance(value, float) and math.isnan(value):
                value = NAN_VALUE if is_float_col else None
            elif isinstance(value, float) and math.isinf(value) and value > 0:
                value = POSITIVE_INF
            elif isinstance(value, float) and math.isinf(value) and value < 0:
                value = NEGATIVE_INF
            value_counts.append((value, count))

        return value_counts

    @staticmethod
    def is_type(value: Any) -> bool:
        return can_narwhalify(value)

    @cached_property
    def nw_schema(self) -> FrameSchema:
        return self.data.collect_schema()

    @cached_property
    def _geometry_columns(self) -> dict[str, GeometryColumnInfo]:
        return find_geometry_columns(self.data)

    def get_field_type(
        self, column_name: str
    ) -> tuple[FieldType, ExternalDataType]:
        info = self._geometry_columns.get(column_name)
        if info is not None:
            return ("geometry", info.external_type)
        return self._get_field_type_from_dtype(column_name)

    def _get_field_type_from_dtype(
        self, column_name: str
    ) -> tuple[FieldType, ExternalDataType]:
        dtype = self.nw_schema[column_name]
        dtype_string = str(dtype)
        if is_narwhals_string_type(dtype):
            return ("string", dtype_string)
        elif dtype == nw.Boolean:
            return ("boolean", dtype_string)
        elif dtype == nw.Duration:
            return ("number", dtype_string)
        elif dtype.is_integer():
            return ("integer", dtype_string)
        elif dtype == nw.Time:
            return ("time", dtype_string)
        elif dtype == nw.Date:
            return ("date", dtype_string)
        elif dtype.is_temporal():
            return ("datetime", dtype_string)
        elif dtype.is_numeric():
            return ("number", dtype_string)
        else:
            return ("unknown", dtype_string)

    def take(self, count: int, offset: int) -> TableManager[Any]:
        if count < 0:
            raise ValueError("Count must be a positive integer")
        if offset < 0:
            raise ValueError("Offset must be a non-negative integer")

        if is_narwhals_lazyframe(self.data):
            return self._take_lazy(self.data, count, offset)

        if offset == 0:
            return self.with_new_data(self.data.head(count))
        return self.with_new_data(self.data[offset : offset + count])

    def _take_lazy(
        self, frame: nw.LazyFrame[IntoLazyFrameT], count: int, offset: int
    ) -> TableManager[Any]:
        native = frame.to_native()
        if nw.dependencies.is_polars_lazyframe(native):
            return self.with_new_data(
                nw.from_native(native.slice(offset, count))
            )
        if nw.dependencies.is_ibis_table(
            native
        ) or nw.dependencies.is_duckdb_relation(native):
            return self.with_new_data(
                nw.from_native(native.limit(count, offset=offset))
            )

        if offset == 0:
            return self.with_new_data(frame.head(count))
        # Narwhals has no portable lazy slicing API for the other backends.
        data = frame.head(offset + count).collect()
        return self.with_new_data(data[offset : offset + count])

    def search(self, query: str) -> TableManager[Any]:
        pattern = f"(?i){regex_literal(query)}"

        expressions: list[Any] = []
        search_frame: nw.DataFrame[Any] | nw.LazyFrame[Any] = self.data
        pandas_native: Any = None
        temp_columns: list[str] = []
        for column, dtype in self.nw_schema.items():
            if column == INDEX_COLUMN_NAME:
                continue
            if column in self._geometry_columns:
                continue
            if is_narwhals_string_type(dtype):
                # Narwhals may report String after sampling leading scalars,
                # even when later pandas object cells are nested.
                if self.data.implementation.is_pandas():
                    if pandas_native is None:
                        search_frame = self.as_frame()
                        pandas_native = search_frame.to_native()
                    if pandas_native[column].dtype == object:
                        search_frame, temp_column = (
                            self._with_masked_pandas_search_column(
                                search_frame,
                                pandas_native[column],
                                temp_columns,
                                _null_nested_pandas_object_value,
                            )
                        )
                        expressions.append(
                            nw.col(temp_column)
                            .cast(nw.String)
                            .str.contains(pattern)
                        )
                        continue
                # Cast to string as pandas may fail for certain values
                expressions.append(
                    nw.col(column).cast(nw.String).str.contains(pattern)
                )
            elif dtype == nw.List(nw.String):
                # TODO: Narwhals doesn't support list.contains
                # expressions.append(
                #     nw.col(column).list.contains(query)
                # )
                pass
            elif (
                dtype.is_numeric()
                or dtype.is_temporal()
                or dtype == nw.Boolean
            ):
                expressions.append(
                    nw.col(column).cast(nw.String).str.contains(pattern)
                )
            elif dtype == nw.Object and self.data.implementation.is_pandas():
                # pandas stores dates, Decimals, UUIDs, and mixed Python
                # scalars as Object. Nested cells are masked per value so
                # search stays independent of row order.
                if pandas_native is None:
                    search_frame = self.as_frame()
                    pandas_native = search_frame.to_native()
                search_frame, temp_column = (
                    self._with_masked_pandas_search_column(
                        search_frame,
                        pandas_native[column],
                        temp_columns,
                        _searchable_pandas_object_value,
                    )
                )
                expressions.append(
                    nw.col(temp_column).cast(nw.String).str.contains(pattern)
                )

        if not expressions:
            # lit(False) is not length-preserving on pandas, so head(0) is
            # the portable empty result when no column can be searched.
            return NarwhalsTableManager(self.data.head(0))

        filtered = search_frame.filter(
            nw.any_horizontal(expressions, ignore_nulls=False)
        )
        if temp_columns:
            filtered = filtered.drop(temp_columns)
        return NarwhalsTableManager(filtered)

    def _with_masked_pandas_search_column(
        self,
        search_frame: nw.DataFrame[Any] | nw.LazyFrame[Any],
        series: Any,
        temp_columns: list[str],
        mapper: Callable[[object], object],
    ) -> tuple[nw.DataFrame[Any] | nw.LazyFrame[Any], str]:
        temp_column = nw.generate_temporary_column_name(
            8, [*self.nw_schema, *temp_columns]
        )
        search_frame = search_frame.with_columns(
            nw.new_series(
                temp_column,
                series.map(mapper),
                backend=search_frame.implementation,
            )
        )
        temp_columns.append(temp_column)
        return search_frame, temp_column

    def get_stats(self, column: str) -> ColumnStats:
        stats = self._get_stats_internal(column)
        import warnings

        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message="Discarding nonzero nanoseconds in conversion",
                category=UserWarning,
            )

            # Normalize values to Python builtins
            for field in msgspec.structs.fields(stats):
                value = getattr(stats, field.name)
                if value is not None:
                    setattr(stats, field.name, unwrap_py_scalar(value))

        return stats

    def _get_stats_internal(self, column: str) -> ColumnStats:
        # If column is not in the dataframe, return empty stats
        if column not in self.nw_schema:
            return ColumnStats()

        frame = self.data.lazy()
        col = nw.col(column)
        dtype = self.nw_schema[column]
        units: dict[str, str] = {}

        # Base expressions for all types
        exprs: dict[str, nw.Expr] = {
            "total": nw.len().alias("total"),
            "nulls": col.null_count(),
        }

        # Arrow lacks temporal quantiles and Ibis support depends on the
        # execution backend. Keep the existing summary fields for both.
        supports_quantiles = (
            not frame.implementation.is_pyarrow()
            and not frame.implementation.is_ibis()
        )

        quantile_interpolation: Literal["nearest", "linear"] = "nearest"
        if frame.implementation.is_duckdb():
            # As of Oct 2025, DuckDB does not support "nearest" interpolation
            quantile_interpolation = "linear"

        def percentiles() -> dict[str, nw.Expr]:
            return {
                f"p{p}": col.quantile(
                    p / 100, interpolation=quantile_interpolation
                )
                for p in (5, 25, 75, 95)
            }

        if column in self._geometry_columns:
            # Geometry columns report only total and nulls.
            pass
        elif is_narwhals_string_type(dtype):
            exprs["unique"] = col.n_unique()
        elif dtype == nw.Boolean:
            exprs.update(
                {
                    "true": col.sum(),  # type: ignore[dict-item]
                    # nulls are neither true nor false
                    "false": nw.len() - col.sum() - col.null_count(),  # type: ignore[dict-item]
                }
            )
        elif dtype == nw.Date or dtype == nw.Time:
            exprs.update(
                {
                    "min": col.min(),
                    "max": col.max(),
                }
            )
            # Arrow does not support mean or quantile
            if not frame.implementation.is_pyarrow():
                exprs["mean"] = col.mean()
                # Quantile not supported on date and time types
                # exprs["median"] = col.quantile(0.5, interpolation="nearest")

        elif dtype == nw.Duration and isinstance(dtype, nw.Duration):
            unit_map = {
                "ms": (col.dt.total_milliseconds, "ms"),
                "ns": (col.dt.total_nanoseconds, "ns"),
                "us": (col.dt.total_microseconds, "μs"),
                "s": (col.dt.total_seconds, "s"),
            }
            method, unit = unit_map[dtype.time_unit]
            res = method()
            exprs.update(
                {
                    "min": res.min(),
                    "max": res.max(),
                    "mean": res.mean(),
                }
            )
            units.update(
                {
                    "min": unit,
                    "max": unit,
                    "mean": unit,
                }
            )
        elif dtype.is_temporal():
            exprs.update(
                {
                    "min": col.min(),
                    "max": col.max(),
                }
            )
            if supports_quantiles:
                exprs.update(
                    {
                        "mean": col.mean(),
                        "median": col.quantile(
                            0.5, interpolation=quantile_interpolation
                        ),
                        **percentiles(),
                    }
                )
        elif dtype.is_numeric():
            exprs.update(
                {
                    "unique": col.n_unique(),
                    "min": col.min(),
                    "max": col.max(),
                    "mean": col.mean(),
                    "std": col.std(),
                    "median": col.median(),
                }
            )
            if supports_quantiles:
                exprs.update(percentiles())

        import warnings

        stats = frame.select(**exprs)
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                message="Mean of empty slice|Degrees of freedom",
                category=RuntimeWarning,
            )
            stats_dict = stats.collect().rows(named=True)[0]

        # Maybe add units to the stats
        for key, value in stats_dict.items():
            if key in units:
                stats_dict[key] = f"{value} {units[key]}"

        # Maybe coerce null count to int
        if stats_dict["nulls"] is not None:
            stats_dict["nulls"] = int(stats_dict["nulls"])

        return ColumnStats(**stats_dict)

    def get_bin_values(self, column: str, num_bins: int) -> list[BinValue]:
        if column not in self.nw_schema:
            LOGGER.error(f"Column {column} not found in schema")
            return []

        dtype = self.nw_schema[column]

        # Some backends (e.g. DuckDB) report Unknown for types like Time
        # until the data is collected. Resolve by checking the collected schema.
        if dtype == nw.Unknown:
            dtype = self.as_frame().schema[column]

        if dtype.is_temporal():
            return self._get_bin_values_temporal(column, dtype, num_bins)

        if not dtype.is_numeric():
            return []

        col = self.as_frame().get_column(column)
        if dtype.is_decimal():
            col = col.cast(nw.Float64)
        return _histogram(col, num_bins)

    def _get_bin_values_temporal(
        self, column: str, dtype: Any, num_bins: int
    ) -> list[BinValue]:
        col = self.as_frame().get_column(column)
        if dtype == nw.Time:
            micros = (
                col.dt.hour().cast(nw.Int64) * 3_600_000_000
                + col.dt.minute().cast(nw.Int64) * 60_000_000
                + col.dt.second().cast(nw.Int64) * 1_000_000
                + col.dt.microsecond().cast(nw.Int64)
            )
        else:
            micros = col.dt.timestamp(time_unit="us")

        # Epoch arithmetic keeps dates and naive timestamps independent of
        # the kernel timezone, including dates before 1970.
        epoch = datetime.datetime(1970, 1, 1)
        tz = getattr(col.min(), "tzinfo", None)
        if tz is not None:
            epoch = epoch.replace(tzinfo=datetime.UTC)

        def restore(value: Any) -> datetime.date | datetime.time:
            # Match the integer cutoff used to count each bin.
            instant = epoch + datetime.timedelta(
                microseconds=math.floor(value)
            )
            if dtype == nw.Time:
                return instant.time()
            if dtype == nw.Date:
                return instant.date()
            return instant.astimezone(tz) if tz is not None else instant

        return [
            BinValue(restore(b.bin_start), restore(b.bin_end), b.count)
            for b in _histogram(micros, num_bins)
            if b.count
        ]

    def _sample_indexes(self, size: int, total: int) -> list[int]:
        """Sample evenly from a list of length `total`"""
        if total <= size:
            return list(range(total))
        return [round(i * (total - 1) / (size - 1)) for i in range(size)]

    @cached_property
    def _lazy_num_rows(self) -> int:
        return int(self.as_lazy_frame().select(nw.len()).collect().item())

    def get_num_rows(self, force: bool = True) -> int | None:
        if is_narwhals_lazyframe(self.data):
            return self._lazy_num_rows if force else None

        if force:
            return self.as_frame().shape[0]

        # Otherwise, we can get the number of rows from the shape
        try:
            return self.data.shape[0]
        except Exception:
            # narwhals will raise on metadata-only frames
            return None

    def get_num_columns(self) -> int:
        return len(self.get_column_names())

    def get_column_names(self) -> list[str]:
        column_names = list(self.nw_schema)
        if INDEX_COLUMN_NAME in column_names:
            column_names.remove(INDEX_COLUMN_NAME)
        return column_names

    def get_unique_column_values(
        self, column: str, *, limit: int | None = None
    ) -> list[str | int | float]:
        if column in self._geometry_columns:
            return []

        def unique_values(expr: nw.Expr) -> list[str | int | float]:
            if is_narwhals_lazyframe(self.data):
                # DuckDB can parse the column name as SQL during deduplication.
                distinct = self.data.select(expr.alias("value")).unique()
                if limit is not None:
                    distinct = distinct.head(limit)
                return distinct.collect()["value"].to_list()

            values = self.data.select(expr)[column].unique()
            if limit is not None:
                values = values.head(limit)
            return values.to_list()

        unsupported: tuple[type[BaseException], ...] = (
            TypeError,
            NotImplementedError,
            nw.exceptions.InvalidOperationError,
            nw.exceptions.UnsupportedDTypeError,
        )
        if self.data.implementation.is_polars():
            import polars as pl

            unsupported += (
                pl.exceptions.InvalidOperationError,
                pl.exceptions.PanicException,
            )

        col = nw.col(column)
        try:
            return unique_values(col)
        except unsupported:
            return unique_values(col.cast(nw.String))

    def get_sample_values(self, column: str) -> list[str | int | float]:
        # Skip lazy frames
        if is_narwhals_lazyframe(self.data):
            return []

        # Sample 3 values from the column
        SAMPLE_SIZE = 3
        try:

            def _json_default(o: Any) -> str:
                if isinstance(o, Enum):
                    return o.name
                return str(o)

            def to_primitive(value: Any) -> str | int | float:
                if isinstance(value, Enum):
                    return value.name
                if isinstance(value, (int, float)):
                    return value
                if isinstance(value, (list, dict)):
                    try:
                        return json.dumps(value, default=_json_default)
                    except (TypeError, ValueError):
                        return str(value)
                return str(value)

            if self.data[column].dtype == nw.Datetime:
                # Drop timezone info for datetime columns
                # It's ok to drop timezone since these are just sample values
                # and not used for any calculations
                values = (
                    self.data[column]
                    .dt.replace_time_zone(None)
                    .head(SAMPLE_SIZE)
                    .to_list()
                )
            else:
                values = self.data[column].head(SAMPLE_SIZE).to_list()
            # For non-numeric columns, NaN represents null values
            # (e.g., pandas 3 with StringDtype stores None as NaN)
            if not self.data[column].dtype.is_numeric():
                import math

                values = [
                    None if isinstance(v, float) and math.isnan(v) else v
                    for v in values
                ]
            # Serialize values to primitives
            return [to_primitive(v) for v in values]
        except BaseException:
            # Catch-all: some libraries like Polars have bugs and raise
            # BaseExceptions, which shouldn't crash the kernel
            # May be metadata-only frame
            return []

    def sort_values(self, by: list[SortArgs]) -> TableManager[Any]:
        if not by:
            return self

        # Extract columns and descending flags for Narwhals/Polars
        columns = [sort_arg.by for sort_arg in by]
        descending = [sort_arg.descending for sort_arg in by]

        return self.with_new_data(
            self.data.sort(columns, descending=descending, nulls_last=True)
        )

    def __repr__(self) -> str:
        rows = self.get_num_rows(force=False)
        columns = self.get_num_columns()
        df_type = str(nw.get_native_namespace(self.data).__name__)
        if rows is None:
            return f"{df_type}: {columns:,} columns"
        return f"{df_type}: {rows:,} rows x {columns:,} columns"
