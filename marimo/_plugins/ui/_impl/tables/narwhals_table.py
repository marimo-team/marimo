# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import datetime
import functools
import io
import json
import math
import uuid
from contextlib import contextmanager
from copy import deepcopy
from enum import Enum
from functools import cached_property
from typing import TYPE_CHECKING, Any, Literal, cast

import msgspec
import narwhals.stable.v2 as nw
from narwhals.dependencies import (
    is_duckdb_relation,
    is_ibis_table,
    is_polars_lazyframe,
)
from narwhals.typing import IntoDataFrameT, IntoLazyFrameT

from marimo import _loggers
from marimo._data.models import BinValue, ColumnStats, ExternalDataType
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
    can_narwhalify,
    dataframe_to_csv,
    downgrade_narwhals_df_to_v1,
    is_narwhals_integer_type,
    is_narwhals_lazyframe,
    is_narwhals_string_type,
    is_narwhals_temporal_type,
    is_narwhals_time_type,
    unwrap_py_scalar,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    import duckdb
    from duckdb.sqltypes import DuckDBPyType

    from marimo._plugins.ui._impl.table import SortArgs

LOGGER = _loggers.marimo_logger()
UNSTABLE_API_WARNING = "`Series.hist` is being called from the stable API although considered an unstable feature."

# Standardize this across libraries
# It should match the table value as closely as possible
NAN_VALUE = "NaN"
POSITIVE_INF = str(float("inf"))
NEGATIVE_INF = str(float("-inf"))


def _duckdb_type_contains_variant(dtype: DuckDBPyType) -> bool:
    if dtype.id == "variant":
        return True
    if dtype.id in {"list", "struct", "map", "array", "union"}:
        return any(
            _duckdb_type_contains_variant(cast("DuckDBPyType", child))
            for name, child in dtype.children
            if dtype.id != "array" or name != "size"
        )
    return False


def _null_nonfinite(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _null_nonfinite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_null_nonfinite(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


@contextmanager
def _duckdb_display_snapshot(
    relation: duckdb.DuckDBPyRelation,
) -> Iterator[duckdb.DuckDBPyRelation]:
    materialize = getattr(relation, "materialize", None)
    if callable(materialize):
        yield materialize()
        return

    # DuckDB 1.x needs a native snapshot to read both projections from one run.
    suffix = uuid.uuid4().hex
    view = f"__marimo_display_source_{suffix}"
    table = f"__marimo_display_data_{suffix}"
    try:
        relation.query(
            view, f"CREATE TEMP TABLE {table} AS SELECT * FROM {view}"
        )
        snapshot = relation.query(view, f"SELECT * FROM {table}")
        assert snapshot is not None
        yield snapshot
    finally:
        try:
            relation.query(view, f"DROP TABLE IF EXISTS {table}")
        finally:
            relation.query(view, f"DROP VIEW IF EXISTS {view}")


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
        if is_narwhals_lazyframe(self.data):
            return self.data.collect()
        return self.data

    def as_frame(self) -> nw.DataFrame[Any]:
        return self._collected_frame

    def as_lazy_frame(self) -> nw.LazyFrame[Any]:
        if is_narwhals_lazyframe(self.data):
            return self.data
        return self.data.lazy()

    @cached_property
    def _duckdb_variant_columns(self) -> dict[str, str]:
        if not self.data.implementation.is_duckdb():
            return {}
        relation = cast("duckdb.DuckDBPyRelation", self.data.to_native())
        return {
            name: str(dtype)
            for name, dtype in zip(
                relation.columns, relation.types, strict=True
            )
            if _duckdb_type_contains_variant(dtype)
        }

    @cached_property
    def _duckdb_variant_rows(self) -> list[dict[str, Any]]:
        relation = cast("duckdb.DuckDBPyRelation", self.data.to_native())
        columns = relation.columns
        # Arrow carries VARIANT's binary storage, not its decoded values.
        if len(self._duckdb_variant_columns) == len(columns):
            return [
                dict(zip(columns, row, strict=True))
                for row in relation.fetchall()
            ]

        expressions = []
        variants = []
        for name in columns:
            quoted = quote_sql_identifier(name, dialect="duckdb")
            if name in self._duckdb_variant_columns:
                expressions.append(f"NULL AS {quoted}")
                variants.append(quoted)
            else:
                expressions.append(quoted)

        with _duckdb_display_snapshot(relation) as snapshot:
            ordinary = cast(
                "nw.LazyFrame[duckdb.DuckDBPyRelation]",
                nw.from_native(snapshot.project(", ".join(expressions))),
            )
            rows = ordinary.collect().rows(named=True)
            values = snapshot.project(", ".join(variants)).fetchall()
            for row, variant_values in zip(rows, values, strict=True):
                row.update(
                    zip(
                        self._duckdb_variant_columns,
                        variant_values,
                        strict=True,
                    )
                )
            return rows

    def prepare_for_display(
        self, page_size: int
    ) -> tuple[TableManager[Any], bool] | None:
        """Prepare a bounded native page when Arrow cannot decode its values."""
        if not self._duckdb_variant_columns:
            return None

        rows = self._duckdb_variant_rows
        page = NarwhalsTableManager(self.data.head(page_size))
        page._duckdb_variant_rows = rows[:page_size]
        return page, len(rows) > page_size

    def with_new_data(
        self, data: nw.DataFrame[Any] | nw.LazyFrame[Any]
    ) -> TableManager[Any]:
        if type(self) is NarwhalsTableManager:
            return NarwhalsTableManager(data)
        # If this call comes from a subclass, we need to call the constructor
        # of the subclass with the native data.
        return self.__class__(data.to_native())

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
        if self._duckdb_variant_columns:
            geometry_columns = self._geometry_columns
            rows = self._duckdb_variant_rows
            if format_mapping:
                rows = [
                    {
                        col: (
                            format_value(col, deepcopy(value), format_mapping)
                            if col in format_mapping
                            and col not in geometry_columns
                            else value
                        )
                        for col, value in row.items()
                    }
                    for row in rows
                ]
        else:
            formatted_manager = self.apply_formatting(format_mapping)
            rows = formatted_manager.as_frame().rows(named=True)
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
        if strict_json and self._duckdb_variant_columns:
            rows = [
                {col: _null_nonfinite(value) for col, value in row.items()}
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
        if INDEX_COLUMN_NAME in self.nw_schema.names():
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
        _unique_name = "__len_count__"

        def _calculate_top_k_rows(
            df: nw.DataFrame[Any] | nw.LazyFrame[Any],
        ) -> nw.DataFrame[Any]:
            result = (
                df.group_by(column)
                .agg(nw.len().alias(_unique_name))
                .sort(
                    [_unique_name, column],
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
    def nw_schema(self) -> nw.Schema:
        return cast(nw.Schema, self.data.collect_schema())

    @cached_property
    def _geometry_columns(self) -> dict[str, GeometryColumnInfo]:
        return find_geometry_columns(self.data)

    def get_field_type(
        self, column_name: str
    ) -> tuple[FieldType, ExternalDataType]:
        info = self._geometry_columns.get(column_name)
        if info is not None:
            return ("geometry", info.external_type)
        if column_name in self._duckdb_variant_columns:
            return ("unknown", self._duckdb_variant_columns[column_name])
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
        elif is_narwhals_time_type(dtype):
            return ("time", dtype_string)
        elif dtype == nw.Date:
            return ("date", dtype_string)
        elif dtype == nw.Datetime or dtype.is_temporal():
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
        if is_polars_lazyframe(native):
            return self.with_new_data(
                nw.from_native(native.slice(offset, count))
            )
        if is_duckdb_relation(native):
            return self.with_new_data(
                nw.from_native(native.limit(count, offset=offset))
            )
        if is_ibis_table(native):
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
        for column, dtype in self.nw_schema.items():
            if column == INDEX_COLUMN_NAME:
                continue
            if column in self._geometry_columns:
                continue
            if is_narwhals_string_type(dtype):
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
                or is_narwhals_temporal_type(dtype)
                or dtype == nw.Boolean
            ):
                expressions.append(
                    nw.col(column).cast(nw.String).str.contains(pattern)
                )

        if not expressions:
            return NarwhalsTableManager(self.data.filter(nw.lit(False)))

        filtered = self.data.filter(
            nw.any_horizontal(expressions, ignore_nulls=False)
        )
        return NarwhalsTableManager(filtered)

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

        # As of Oct 2025, pyarrow and ibis do not support quantiles
        # through narwhals
        supports_numeric_quantiles = (
            not frame.implementation.is_pyarrow()
            and not frame.implementation.is_ibis()
        )
        supports_temporal_quantiles = (
            not frame.implementation.is_pyarrow()
            and not frame.implementation.is_ibis()
        )

        quantile_interpolation: Literal["nearest", "linear"] = "nearest"
        if frame.implementation.is_duckdb():
            # As of Oct 2025, DuckDB does not support "nearest" interpolation
            quantile_interpolation = "linear"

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
        elif (dtype == nw.Date) or is_narwhals_time_type(dtype):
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
        elif is_narwhals_temporal_type(dtype):
            exprs.update(
                {
                    "min": col.min(),
                    "max": col.max(),
                }
            )
            if supports_temporal_quantiles:
                exprs.update(
                    {
                        "mean": col.mean(),
                        "median": col.quantile(
                            0.5, interpolation=quantile_interpolation
                        ),
                        "p5": col.quantile(
                            0.05, interpolation=quantile_interpolation
                        ),
                        "p25": col.quantile(
                            0.25, interpolation=quantile_interpolation
                        ),
                        "p75": col.quantile(
                            0.75, interpolation=quantile_interpolation
                        ),
                        "p95": col.quantile(
                            0.95, interpolation=quantile_interpolation
                        ),
                    }
                )
        elif is_narwhals_integer_type(dtype) or dtype.is_numeric():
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
            if supports_numeric_quantiles:
                exprs.update(
                    {
                        "p5": col.quantile(
                            0.05, interpolation=quantile_interpolation
                        ),
                        "p25": col.quantile(
                            0.25, interpolation=quantile_interpolation
                        ),
                        "p75": col.quantile(
                            0.75, interpolation=quantile_interpolation
                        ),
                        "p95": col.quantile(
                            0.95, interpolation=quantile_interpolation
                        ),
                    }
                )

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

        # Downgrade to v1 since v2 does not support the hist() method yet
        downgraded_df = downgrade_narwhals_df_to_v1(self.as_frame())
        col = downgraded_df.get_column(column)

        # If the column is decimal, we need to convert it to float
        if dtype.is_decimal():
            import narwhals.stable.v1 as nw1

            col = col.cast(nw1.Float64)

        bin_start = col.min()
        bin_values: list[BinValue] = []

        import warnings

        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", message=UNSTABLE_API_WARNING, category=UserWarning
            )
            hist = col.hist(bin_count=num_bins)

        for bin_end, count in hist.iter_rows(named=False):
            bin_values.append(
                BinValue(bin_start=bin_start, bin_end=bin_end, count=count)
            )
            bin_start = bin_end
        return bin_values

    def _get_bin_values_temporal(
        self, column: str, dtype: Any, num_bins: int
    ) -> list[BinValue]:
        """
        Get bin values for a temporal column.

        nw.hist does not support temporal columns, so we convert to numeric
        and then convert back to temporal values.
        """
        # Downgrade to v1 since v2 does not support the hist() method yet
        downgraded_df = downgrade_narwhals_df_to_v1(self.as_frame())
        col = downgraded_df.get_column(column)

        if dtype == nw.Time:
            # Convert to timestamp in ms
            col_in_ms = (
                col.dt.hour().cast(nw.Int64) * 3600000
                + col.dt.minute().cast(nw.Int64) * 60000
                + col.dt.second().cast(nw.Int64) * 1000
                + col.dt.microsecond().cast(nw.Int64) // 1000
            )
        else:
            col_in_ms = col.dt.timestamp(time_unit="ms")

        import warnings

        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", message=UNSTABLE_API_WARNING, category=UserWarning
            )
            hist = col_in_ms.hist(bin_count=num_bins)

        bin_values = []
        ms_time = 1000

        bin_start = col.min()

        for bin_end, count in hist.iter_rows(named=False):
            if dtype == nw.Time:
                hours = bin_end // 3600000
                minutes = (bin_end % 3600000) // 60000
                seconds = (bin_end % 60000) // 1000
                microseconds = (bin_end % 1000) * 1000
                bin_end = datetime.time(
                    int(hours), int(minutes), int(seconds), int(microseconds)
                )
            elif dtype == nw.Date:
                # Use timedelta to handle dates before Unix epoch (1970)
                # which cause OSError on Windows with fromtimestamp
                try:
                    bin_end = datetime.date.fromtimestamp(bin_end / ms_time)
                except (OSError, OverflowError, ValueError):
                    # Fall back to timedelta calculation for old dates
                    epoch = datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC)
                    bin_end_dt = epoch + datetime.timedelta(
                        seconds=bin_end / ms_time
                    )
                    bin_end = bin_end_dt.date()
            else:
                # Use timedelta to handle datetimes before Unix epoch (1970)
                # which cause OSError on Windows with fromtimestamp
                try:
                    bin_end = datetime.datetime.fromtimestamp(
                        bin_end / ms_time
                    )
                except (OSError, OverflowError, ValueError):
                    # Fall back to timedelta calculation for old dates
                    epoch = datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC)
                    bin_end = epoch + datetime.timedelta(
                        seconds=bin_end / ms_time
                    )
                    # Remove timezone to match fromtimestamp behavior
                    bin_end = bin_end.replace(tzinfo=None)

            # Only append if the count is greater than 0
            if count > 0:
                bin_values.append(
                    BinValue(bin_start=bin_start, bin_end=bin_end, count=count)
                )
            bin_start = bin_end
        return bin_values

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
        column_names = self.nw_schema.names()
        if INDEX_COLUMN_NAME in column_names:
            column_names.remove(INDEX_COLUMN_NAME)
        return column_names

    def get_unique_column_values(self, column: str) -> list[str | int | float]:
        if column in self._geometry_columns:
            return []
        frame = self.data.select(nw.col(column))
        if is_narwhals_lazyframe(frame):
            frame = frame.collect()
        try:
            return frame[column].unique().to_list()
        except BaseException:
            # Catch-all: some libraries like Polars have bugs and raise
            # BaseExceptions, which shouldn't crash the kernel
            # If an exception occurs, try converting to strings first
            return frame[column].cast(nw.String).unique().to_list()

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
