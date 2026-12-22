# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import functools
import inspect
import io
import json
import math
from functools import cached_property
from typing import Any

import narwhals.stable.v2 as nw

from marimo import _loggers
from marimo._data.models import (
    ExternalDataType,
)
from marimo._messaging.msgspec_encoder import enc_hook
from marimo._output.data.data import sanitize_json_bigint
from marimo._plugins.ui._impl.tables.format import (
    FormatMapping,
    format_value,
)
from marimo._plugins.ui._impl.tables.geometry import (
    GeometryColumnInfo,
    GeometryEncoding,
    format_geometry_cell,
    polars_geometry_values,
)
from marimo._plugins.ui._impl.tables.narwhals_table import NarwhalsTableManager
from marimo._plugins.ui._impl.tables.table_manager import (
    FieldType,
    TableManager,
    TableManagerFactory,
    regex_literal,
)

LOGGER = _loggers.marimo_logger()

_DURATION_FORMAT = "polars"


def _sanitize_map_json(value: object) -> object:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, list):
        return [_sanitize_map_json(item) for item in value]
    if isinstance(value, dict):
        return {key: _sanitize_map_json(item) for key, item in value.items()}
    return value


class PolarsTableManagerFactory(TableManagerFactory):
    @staticmethod
    def package_name() -> str:
        return "polars"

    @staticmethod
    @functools.lru_cache(maxsize=1)
    def create() -> type[TableManager[Any]]:
        import polars as pl
        import polars.selectors as cs

        supports_decimal_comma = (
            "decimal_comma"
            in inspect.signature(pl.DataFrame.write_csv).parameters
        )
        map_dtype = getattr(pl, "Map", None)

        def contains_map(
            dtype: pl.DataType | pl.datatypes.DataTypeClass,
        ) -> bool:
            if map_dtype is not None and isinstance(dtype, map_dtype):
                return True
            if isinstance(dtype, (pl.List, pl.Array)):
                return contains_map(dtype.inner)
            if isinstance(dtype, pl.Struct):
                return any(contains_map(field.dtype) for field in dtype.fields)
            return False

        def supports_native_json(
            dtype: pl.DataType | pl.datatypes.DataTypeClass,
        ) -> bool:
            # Native JSON encoding can panic on unsupported nested dtypes.
            if isinstance(dtype, (pl.List, pl.Array)):
                return supports_native_json(dtype.inner)
            if isinstance(dtype, pl.Struct):
                return all(
                    supports_native_json(field.dtype) for field in dtype.fields
                )
            return (
                dtype in (pl.String, pl.Boolean, pl.Null)
                or dtype.is_integer()
                or dtype.is_float()
            )

        def prepare_json_expr(
            expression: pl.Expr,
            dtype: pl.DataType | pl.datatypes.DataTypeClass,
        ) -> pl.Expr:
            if supports_native_json(dtype):
                return expression
            if dtype.is_temporal():
                time_format = (
                    "iso" if isinstance(dtype, pl.Duration) else "iso:strict"
                )
                return expression.dt.to_string(time_format)
            if map_dtype is not None and isinstance(dtype, map_dtype):
                return prepare_json_expr(
                    expression.map.entries(),
                    pl.List(
                        pl.Struct({"key": dtype.key, "value": dtype.value})
                    ),
                )
            if isinstance(dtype, (pl.List, pl.Array)):
                inner = prepare_json_expr(pl.element(), dtype.inner)
                if isinstance(dtype, pl.List):
                    return expression.list.eval(inner)
                return expression.arr.eval(inner)
            if isinstance(dtype, pl.Struct):
                # Polars expands regex and wildcard field names as selectors.
                expression = expression.struct.rename_fields(
                    [str(index) for index in range(len(dtype.fields))]
                )
                return expression.struct.with_fields(
                    [
                        prepare_json_expr(
                            expression.struct[index], field.dtype
                        ).alias(str(index))
                        for index, field in enumerate(dtype.fields)
                        if not supports_native_json(field.dtype)
                    ]
                ).struct.rename_fields([field.name for field in dtype.fields])
            return expression

        def geometry_preview(
            column: pl.Series, info: GeometryColumnInfo
        ) -> pl.Series | pl.Expr:
            try:
                values = polars_geometry_values(column, info)
            except (ImportError, pl.exceptions.PolarsError):
                # Some native layouts (such as boxes) have no WKT.
                return (
                    pl.when(column.is_not_null())
                    .then(pl.lit(f"<{info.external_type}>"))
                    .alias(column.name)
                )
            encoding: GeometryEncoding = (
                "wkb" if info.encoding == "wkb" else "wkt"
            )
            return pl.Series(
                column.name,
                [format_geometry_cell(value, encoding) for value in values],
                dtype=pl.String,
            )

        class PolarsTableManager(
            NarwhalsTableManager[pl.DataFrame, pl.LazyFrame]
        ):
            type = "polars"

            def __init__(self, data: pl.DataFrame | pl.LazyFrame) -> None:
                self._original_data = data
                super().__init__(nw.from_native(data))

            def collect(self) -> pl.DataFrame:
                native: Any = self._original_data
                if isinstance(native, pl.LazyFrame):
                    return native.collect()
                if isinstance(native, pl.DataFrame):
                    return native
                raise ValueError(f"Unsupported native type: {type(native)}")

            def take(self, count: int, offset: int) -> PolarsTableManager:
                if count < 0:
                    raise ValueError("Count must be a positive integer")
                if offset < 0:
                    raise ValueError("Offset must be a non-negative integer")

                return PolarsTableManager(
                    self._original_data.slice(offset, count)
                )

            @cached_property
            def schema(self) -> dict[str, pl.DataType]:
                if isinstance(self._original_data, pl.LazyFrame):
                    # Less expensive operation
                    return self._original_data.collect_schema()
                return self._original_data.schema

            def to_arrow_ipc(self) -> bytes:
                out = io.BytesIO()
                self.collect().write_ipc(out)
                return out.getvalue()

            # We override narwhals's to_csv to handle polars
            # nested data types.
            def to_csv_str(
                self,
                format_mapping: FormatMapping | None = None,
                separator: str | None = None,
                decimal_comma: bool = False,
            ) -> str:
                resolved_separator = (
                    separator if separator is not None else ","
                )
                _data = self.apply_formatting(format_mapping).collect()

                def write_csv(frame: pl.DataFrame) -> str:
                    if supports_decimal_comma:
                        return frame.write_csv(
                            separator=resolved_separator,
                            decimal_comma=decimal_comma,
                        )
                    if decimal_comma:
                        frame = frame.with_columns(
                            cs.float()
                            .cast(pl.String)
                            .str.replace(".", ",", literal=True)
                        )
                    return frame.write_csv(separator=resolved_separator)

                try:
                    return write_csv(_data)
                except pl.exceptions.ComputeError:
                    # Likely CSV format does not support nested data or objects
                    # Try to convert columns to json or strings
                    result = _data
                    for column in result.get_columns():
                        dtype = column.dtype
                        if contains_map(dtype):
                            result = result.with_columns(
                                self._nested_to_json(column)
                            )
                        elif isinstance(dtype, pl.Struct):
                            result = result.with_columns(
                                column.struct.json_encode()
                            )
                        elif isinstance(dtype, pl.List):
                            result = result.with_columns(
                                column.cast(pl.List(pl.Utf8)).list.join(",")
                            )
                        elif isinstance(dtype, pl.Array):
                            result = result.with_columns(
                                column.cast(
                                    pl.Array(pl.Utf8, shape=dtype.shape)
                                ).arr.join(",")
                            )
                        elif isinstance(dtype, pl.Object):
                            result = self._cast_object_to_string(
                                result, column
                            )
                        elif isinstance(dtype, pl.Duration):
                            result = self._convert_time_to_string(
                                result, column
                            )
                    return write_csv(result)

            def _nested_to_json(self, column: pl.Series) -> pl.Series:
                # Entry arrays preserve non-string and repeated keys.
                values = column.rename("value")
                if map_dtype is not None and isinstance(
                    values.dtype, map_dtype
                ):
                    values = values.map.entries()
                if not supports_native_json(values.dtype):
                    expression = prepare_json_expr(
                        pl.col(values.name), values.dtype
                    )
                    values = values.to_frame().select(expression).to_series()
                if supports_native_json(values.dtype):
                    # Polars JSON encoding requires a Struct root.
                    encoded = (
                        values.to_frame()
                        .to_struct("row")
                        .struct.json_encode()
                        .str.strip_prefix('{"value":')
                        .str.strip_suffix("}")
                    )
                    return encoded.set(values.is_null(), None).alias(
                        column.name
                    )

                return pl.Series(
                    column.name,
                    [
                        json.dumps(
                            _sanitize_map_json(value),
                            default=enc_hook,
                            ensure_ascii=False,
                            allow_nan=False,
                            separators=(",", ":"),
                        )
                        if value is not None
                        else None
                        for value in values.to_list()
                    ],
                    dtype=pl.String,
                )

            def to_json_str(
                self,
                format_mapping: FormatMapping | None = None,
                strict_json: bool = False,
                ensure_ascii: bool = True,
            ) -> str:
                def to_json(
                    result: pl.DataFrame,
                ) -> list[dict[str, Any]] | str:
                    """
                    to_dicts preserves nans, infs and is more accurate than write_json.
                    By default, we use to_dicts unless strict_json is True
                    """
                    if strict_json:
                        try:
                            return result.write_json()
                        except Exception as e:
                            LOGGER.warning(
                                "Error serializing to JSON. Falling back to to_dicts. Error: %s",
                                e,
                            )
                    return result.to_dicts()

                result = self.apply_formatting(format_mapping).collect()
                if self._geometry_columns:
                    result = result.with_columns(
                        geometry_preview(result[name], info)
                        for name, info in self._geometry_columns.items()
                    )
                try:
                    for column in result.get_columns():
                        dtype = column.dtype
                        if isinstance(dtype, pl.Duration):
                            result = self._convert_time_to_string(
                                result, column
                            )
                        # https://github.com/marimo-team/marimo/issues/7032
                        # Polars issue with ordering and write_json for enums, so we convert to strings
                        elif isinstance(dtype, pl.List) and isinstance(
                            dtype.inner, (pl.Enum, pl.Categorical)
                        ):
                            # Convert each element in the list to a string
                            result = result.with_columns(
                                pl.col(column.name).cast(pl.List(pl.String))
                            )
                    return sanitize_json_bigint(
                        to_json(result), ensure_ascii=ensure_ascii
                    )
                except (
                    BaseException
                ):  # Sometimes, polars throws a generic exception
                    LOGGER.info(
                        "Failed to write json. Converting columns to string values."
                    )
                    converted_columns = []
                    for column in result.get_columns():
                        dtype = column.dtype
                        if isinstance(dtype, pl.Object):
                            result = self._cast_object_to_string(
                                result, column
                            )
                            converted_columns.append(column.name)
                        elif isinstance(dtype, pl.Binary):
                            result = self._cast_binary_to_base64(
                                result, column
                            )
                            converted_columns.append(column.name)
                        elif str(dtype) == "Int128":
                            # Use string comparison because pl.Int128 doesn't exist on older versions
                            # As of writing this, Int128 to json is not supported by polars
                            LOGGER.warning(
                                "Column %s is of type Int128, which is not supported. Converting to string.",
                                column.name,
                            )
                            result = result.with_columns(
                                column.cast(pl.String)
                            )
                            converted_columns.append(column.name)
                        elif isinstance(dtype, pl.Duration):
                            result = self._convert_time_to_string(
                                result, column
                            )
                            converted_columns.append(column.name)
                    if converted_columns:
                        LOGGER.info(
                            "Converted columns %s to safe values.",
                            ", ".join(f"'{col}'" for col in converted_columns),
                        )

                    return sanitize_json_bigint(
                        to_json(result), ensure_ascii=ensure_ascii
                    )

            def _convert_time_to_string(
                self, result: pl.DataFrame, column: pl.Series
            ) -> pl.DataFrame:
                # Converts to human readable format
                return result.with_columns(
                    column.dt.to_string(format=_DURATION_FORMAT)
                )

            def _cast_object_to_string(
                self, df: pl.DataFrame, column: pl.Series
            ) -> pl.DataFrame:
                import warnings

                with warnings.catch_warnings(record=True):
                    return df.with_columns(
                        # As of writing this, cast(pl.String) doesn't work
                        # for pl.Object types, so we use map_elements
                        column.map_elements(
                            lambda v: str(v),
                            return_dtype=pl.String,
                        )
                    )

            def _cast_binary_to_base64(
                self, df: pl.DataFrame, column: pl.Series
            ) -> pl.DataFrame:
                try:
                    return df.with_columns(column.cast(pl.String))
                except pl.exceptions.ComputeError:
                    return self._cast_object_to_string(df, column)

            def apply_formatting(
                self, format_mapping: FormatMapping | None
            ) -> PolarsTableManager:
                if not format_mapping:
                    return self

                _data = self.collect()
                for col in _data.columns:
                    if (
                        col in format_mapping
                        and col not in self._geometry_columns
                    ):
                        _data = _data.with_columns(
                            pl.Series(
                                col,
                                [
                                    format_value(col, x, format_mapping)
                                    for x in _data[col]
                                ],
                            )
                        )
                return PolarsTableManager(_data)

            @staticmethod
            def is_type(value: Any) -> bool:
                return isinstance(value, (pl.DataFrame, pl.LazyFrame))

            def search(self, query: str) -> PolarsTableManager:
                pattern = f"(?i){regex_literal(query)}"

                expressions: list[pl.Expr] = []
                for column, dtype in self.schema.items():
                    if column in self._geometry_columns:
                        continue
                    expr = pl.col(column)
                    if dtype == pl.List(pl.Utf8):
                        expressions.append(expr.list.contains(query.lower()))
                        continue

                    if isinstance(dtype, pl.Duration):
                        expr = expr.dt.to_string(format=_DURATION_FORMAT)
                    elif (
                        dtype.is_numeric()
                        or dtype.is_temporal()
                        or dtype == pl.Boolean
                    ):
                        expr = expr.cast(pl.String)
                    elif dtype != pl.String:
                        continue

                    expressions.append(expr.str.contains(pattern))

                if not expressions:
                    return self

                filtered = self._original_data.filter(
                    pl.any_horizontal(expressions)
                )
                return PolarsTableManager(filtered)

            # We override the default implementation to use polars's
            # internal fields since they get displayed in the UI.
            def _get_field_type_from_dtype(
                self, column_name: str
            ) -> tuple[FieldType, ExternalDataType]:
                dtype = self.schema[column_name]
                try:
                    dtype_string = dtype._string_repr()
                except (TypeError, AttributeError):
                    dtype_string = str(dtype)
                if (
                    dtype == pl.String
                    or dtype == pl.Categorical
                    or dtype == pl.Enum
                ):
                    return ("string", dtype_string)
                elif dtype == pl.Boolean:
                    return ("boolean", dtype_string)
                elif dtype.is_integer():
                    return ("integer", dtype_string)
                elif (
                    dtype.is_float()
                    or dtype.is_numeric()
                    or dtype.is_decimal()
                ):
                    return ("number", dtype_string)
                elif dtype == pl.Date:
                    return ("date", dtype_string)
                elif dtype == pl.Time:
                    return ("time", dtype_string)
                elif dtype == pl.Duration:
                    return ("number", dtype_string)
                elif dtype == pl.Datetime or dtype.is_temporal():
                    return ("datetime", dtype_string)
                else:
                    return ("unknown", dtype_string)

        return PolarsTableManager
