# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import datetime
import decimal
from dataclasses import replace
from typing import TYPE_CHECKING, Any, assert_never, overload

import narwhals.stable.v2 as nw
from narwhals.stable.v2 import col
from narwhals.typing import IntoLazyFrame

from marimo._dependencies.dependencies import DependencyManager
from marimo._plugins.ui._impl.dataframes.transforms.print_code import (
    POLARS_EXPLICIT_EXPLODE_MIN_VERSION,
    python_print_ibis,
    python_print_narwhals,
    python_print_pandas,
    python_print_polars,
    python_print_transforms,
)
from marimo._plugins.ui._impl.dataframes.transforms.types import (
    AggregateTransform,
    ColumnConversionTransform,
    ExpandDictTransform,
    ExplodeColumnsTransform,
    FilterCondition,
    FilterGroup,
    FilterRowsTransform,
    GroupByTransform,
    PivotTransform,
    RangeValue,
    RenameColumnTransform,
    SampleRowsTransform,
    SelectColumnsTransform,
    ShuffleRowsTransform,
    SortColumnTransform,
    Transform,
    TransformHandler,
    UniqueTransform,
    ibis_decimal_literal,
    temporal_filter_type,
)
from marimo._plugins.ui._impl.tables.narwhals_table import (
    NAN_VALUE,
    NEGATIVE_INF,
    POSITIVE_INF,
)
from marimo._plugins.ui._impl.tables.table_manager import regex_literal
from marimo._utils.narwhals_utils import collect_and_preserve_type

if TYPE_CHECKING:
    from collections.abc import Callable

    import pandas as pd
    import polars as pl
    from narwhals import Schema
    from narwhals.expr import Expr
    from typing_extensions import TypeIs


__all__ = [
    "NarwhalsTransformHandler",
]


DataFrame = nw.LazyFrame[IntoLazyFrame]


def _pivot_names(
    rows: list[tuple[Any, ...]], index_columns: list[str], aggregation: str
) -> list[str]:
    # Reserve literal names before assigning names to rows with nulls.
    names = [""] * len(rows)
    used = set(index_columns)
    for i, row in sorted(
        enumerate(rows), key=lambda item: (None in item[1], repr(item[1]))
    ):
        name = "_".join(map(str, row))
        while f"{name}_{aggregation}" in used:
            name += "_"
        names[i] = f"{name}_{aggregation}"
        used.add(names[i])
    return names


def convert_value(v: Any, converter: Callable[[str], Any]) -> Any:
    """
    Convert a value whether it's a list or single value.
    Ignore None as they usually raise errors when converted
    """
    if isinstance(v, RangeValue):
        return RangeValue(
            min=converter(str(v.min)),
            max=converter(str(v.max)),
        )

    if isinstance(v, (tuple, list)):
        return [
            converter(str(item)) if item is not None else None for item in v
        ]
    if v is None:
        return None
    return converter(str(v))


def is_pandas_decimal(series: pd.Series) -> bool:
    if series.dtype != object:
        return False

    import pandas as pd

    # Narwhals can infer String if the first 100 values are null.
    inferred = pd.api.types.infer_dtype(series.head(100))
    if inferred == "empty":
        inferred = pd.api.types.infer_dtype(series)
    return inferred == "decimal"


class NarwhalsTransformHandler(TransformHandler[DataFrame]):
    @staticmethod
    def handle_column_conversion(
        df: DataFrame, transform: ColumnConversionTransform
    ) -> DataFrame:
        # Convert numpy dtype string to narwhals dtype
        data_type_str = transform.data_type.replace("_", "").lower()

        # Map numpy/pandas dtype strings to narwhals dtypes
        dtype_map = {
            "int8": nw.Int8,
            "int16": nw.Int16,
            "int32": nw.Int32,
            "int64": nw.Int64,
            "uint8": nw.UInt8,
            "uint16": nw.UInt16,
            "uint32": nw.UInt32,
            "uint64": nw.UInt64,
            "float32": nw.Float32,
            "float64": nw.Float64,
            "bool": nw.Boolean,
            "str": nw.String,
            "string": nw.String,
            "datetime64": nw.Datetime,
            "date": nw.Date,
        }

        narwhals_dtype = dtype_map.get(data_type_str)
        if narwhals_dtype is None:
            raise ValueError(f"Unsupported dtype: {transform.data_type}")

        # Narwhals' temporal parsers do not expose Polars' strict option.
        native_df = df.to_native()
        if (
            nw.dependencies.is_polars_lazyframe(native_df)
            and data_type_str in {"date", "datetime64"}
            and df.collect_schema()[transform.column_id] == nw.String
        ):
            import polars as pl

            column = pl.col(f"^{regex_literal(transform.column_id)}$")
            strict = transform.errors == "raise"
            if data_type_str == "date":
                parsed = column.str.to_date(strict=strict)
            else:
                parsed = column.str.to_datetime(strict=strict)
            return nw.from_native(native_df.with_columns(parsed))

        if transform.errors == "ignore":
            # For ignore mode, wrap cast in a try-except at the expression level
            # This will set invalid values to null rather than failing
            try:
                # Try casting with null handling for errors
                casted = col(transform.column_id).cast(narwhals_dtype)  # type: ignore[arg-type]
                result = df.with_columns(casted)
            except Exception:
                # If cast fails entirely, return original dataframe
                result = df
        else:
            # For raise mode, let exceptions propagate
            result = df.with_columns(
                col(transform.column_id).cast(narwhals_dtype)  # type: ignore[arg-type]
            )
        return result

    @staticmethod
    def handle_rename_column(
        df: DataFrame, transform: RenameColumnTransform
    ) -> DataFrame:
        return df.rename({transform.column_id: str(transform.new_column_id)})

    @staticmethod
    def handle_sort_column(
        df: DataFrame, transform: SortColumnTransform
    ) -> DataFrame:
        result = df.sort(
            transform.column_id,
            descending=not transform.ascending,
            nulls_last=transform.na_position == "last",
        )
        return result

    @staticmethod
    def _evaluate_condition(
        df: DataFrame,
        condition: FilterCondition,
        ibis_literals: dict[str, Any],
    ) -> tuple[Expr, FilterCondition]:
        column = col(condition.column_id)
        column_name = str(condition.column_id)
        value = condition.value
        schema = df.collect_schema()
        dtype = schema.get(column_name)
        is_decimal = dtype is not None and dtype.is_decimal()
        if df.implementation.is_pandas() and dtype in (nw.Object, nw.String):
            native = df.to_native()
            if nw.dependencies.is_pandas_dataframe(native):
                is_decimal = is_pandas_decimal(native[condition.column_id])

        # Convert string values to the appropriate type based on dtype
        if temporal := temporal_filter_type(dtype):
            value = convert_value(value, temporal.fromisoformat)
        elif dtype == nw.Object and not is_decimal:
            # Object dtype may contain date/datetime values
            # (e.g., pandas stores these as Python objects)
            try:
                sample = (
                    df.select(column_name)
                    .filter(~col(column_name).is_null())
                    .head(1)
                    .collect()
                    .get_column(column_name)
                    .to_list()
                )
                if sample:
                    if isinstance(sample[0], datetime.datetime):
                        value = convert_value(
                            value, datetime.datetime.fromisoformat
                        )
                    elif isinstance(sample[0], datetime.date):
                        value = convert_value(
                            value, datetime.date.fromisoformat
                        )
                    elif isinstance(sample[0], datetime.time):
                        value = convert_value(
                            value, datetime.time.fromisoformat
                        )
            except Exception:
                pass

        # If the value includes NaNs or infs, we convert to floats so the filters apply correctly
        if (
            isinstance(value, tuple)
            and any(
                token in value
                for token in [NAN_VALUE, POSITIVE_INF, NEGATIVE_INF]
            )
            and dtype is not None
            and dtype.is_float()  # Note: this doesn't cover Object types for pandas
        ):
            value = convert_value(value, float)
            condition = replace(condition, value=value)
        elif is_decimal and condition.operator not in (
            "is_null",
            "is_not_null",
        ):
            value = convert_value(value, decimal.Decimal)
            condition = replace(condition, value=value)
            if df.implementation.is_ibis():
                import ibis  # type: ignore[import-not-found]

                def literal(text: str) -> Any:
                    text, dtype = ibis_decimal_literal(decimal.Decimal(text))
                    # Numeric SQL literals in scientific notation can round
                    # before the cast. Cast the string instead.
                    expr = ibis.literal(text).cast(dtype)
                    if condition.operator in ("in", "not_in"):
                        return expr
                    # Narwhals accepts Ibis literals but not scalar casts.
                    name = f"__decimal_{len(ibis_literals)}"
                    while name in schema:
                        name += "_"
                    ibis_literals[name] = expr
                    return col(name)

                value = convert_value(value, literal)

        # Build the expression based on the operator
        condition_expr: nw.Expr

        is_negated = condition.negate
        operator = condition.comparison_operator
        match operator:
            case "==" | "equals":
                condition_expr = column == value
            case "!=" | "does_not_equal":
                condition_expr = column != value
            case ">":
                condition_expr = column > value
            case "<":
                condition_expr = column < value
            case ">=":
                condition_expr = column >= value
            case "<=":
                condition_expr = column <= value
            case "is_true":
                condition_expr = (
                    column == False  # type: ignore[comparison-overlap] # noqa: E712
                    if is_negated
                    else column == True  # type: ignore[comparison-overlap] # noqa: E712
                )
            case "is_false":
                condition_expr = (
                    column == True  # type: ignore[comparison-overlap] # noqa: E712
                    if is_negated
                    else column == False  # type: ignore[comparison-overlap] # noqa: E712
                )
            case "is_null":
                condition_expr = (
                    ~column.is_null() if is_negated else column.is_null()
                )
            case "is_not_null":
                condition_expr = (
                    column.is_null() if is_negated else ~column.is_null()
                )
            case "contains":
                base_expr = column.fill_null("").str.contains(
                    str(value), literal=True
                )
                condition_expr = (
                    ~base_expr & ~column.is_null() if is_negated else base_expr
                )
            case "regex":
                base_expr = column.fill_null("").str.contains(
                    str(value), literal=False
                )
                condition_expr = (
                    ~base_expr & ~column.is_null() if is_negated else base_expr
                )
            case "starts_with":
                base_expr = column.fill_null("").str.starts_with(str(value))
                condition_expr = (
                    ~base_expr & ~column.is_null() if is_negated else base_expr
                )
            case "ends_with":
                base_expr = column.fill_null("").str.ends_with(str(value))
                condition_expr = (
                    ~base_expr & ~column.is_null() if is_negated else base_expr
                )
            case "in" | "not_in":
                assert isinstance(value, (tuple, list))
                # SQL NOT IN (..., NULL) never returns true.
                items = [item for item in value if item is not None]
                exclude = operator == "not_in"
                if is_decimal and items and df.implementation.is_polars():
                    # Polars 1.x requires equal scales for is_in. Casting the
                    # operands to the column scale can round them into a match.
                    matches = nw.any_horizontal(
                        [column == item for item in items], ignore_nulls=False
                    )
                else:
                    matches = column.is_in(items)
                if is_decimal or not items or exclude:
                    matches = matches.fill_null(False)
                if len(items) != len(value):
                    matches = matches | column.is_null()
                condition_expr = ~matches if exclude else matches
            case "between":
                if isinstance(value, RangeValue):
                    if is_negated:
                        condition_expr = (column < value.min) | (
                            column > value.max
                        )
                    else:
                        condition_expr = (column >= value.min) & (
                            column <= value.max
                        )
                else:
                    raise TypeError(
                        f"between operator requires RangeValue, got {type(value)}"
                    )
            case "is_empty":
                condition_expr = (
                    (column != "") | column.is_null()
                    if is_negated
                    else (column == "") & ~column.is_null()
                )
            case _:
                assert_never(operator)

        # Preserve the exact temporal operands even if the filter removes all rows.
        operand = value.min if isinstance(value, RangeValue) else value
        if isinstance(operand, (datetime.date, datetime.time)) and (
            df.implementation.is_pandas() or df.implementation.is_polars()
        ):
            condition = replace(condition, value=value)
        return condition_expr, condition

    @staticmethod
    def _evaluate_filter_group(
        df: DataFrame, group: FilterGroup, ibis_literals: dict[str, Any]
    ) -> tuple[Expr | None, FilterGroup]:
        operator = group.operator
        resolved: list[FilterCondition | FilterGroup] = []
        filter_expr: Expr | None = None

        for condition in group.children:
            expr: Expr | None = None
            child: FilterCondition | FilterGroup
            if isinstance(condition, FilterCondition):
                expr, child = NarwhalsTransformHandler._evaluate_condition(
                    df, condition, ibis_literals
                )
            elif isinstance(condition, FilterGroup):
                expr, child = NarwhalsTransformHandler._evaluate_filter_group(
                    df, condition, ibis_literals
                )
            else:
                assert_never(condition)

            resolved.append(child)
            if expr is None:
                continue

            if filter_expr is None:
                filter_expr = expr
            else:
                if operator == "and":
                    filter_expr = filter_expr & expr
                elif operator == "or":
                    filter_expr = filter_expr | expr
                else:
                    assert_never(operator)

        if filter_expr is not None and group.negate:
            filter_expr = ~filter_expr

        return filter_expr, replace(group, children=tuple(resolved))

    @staticmethod
    def handle_filter_rows(
        df: DataFrame, transform: FilterRowsTransform
    ) -> tuple[DataFrame, FilterRowsTransform]:
        ibis_literals: dict[str, Any] = {}
        filter_expr, where = NarwhalsTransformHandler._evaluate_filter_group(
            df, transform.where, ibis_literals
        )

        if filter_expr is None:
            return df, transform

        if transform.operation == "remove_rows":
            filter_expr = ~filter_expr
        elif transform.operation != "keep_rows":
            assert_never(transform.operation)
        if ibis_literals:
            table = df.to_native()
            assert nw.dependencies.is_ibis_table(table)
            extended = nw.from_native(table.mutate(**ibis_literals)).lazy()
            result = extended.filter(filter_expr).drop(*ibis_literals)
        else:
            result = df.filter(filter_expr)
        return result, replace(transform, where=where)

    @staticmethod
    def handle_group_by(
        df: DataFrame, transform: GroupByTransform
    ) -> DataFrame:
        aggs: list[Expr] = []
        group_by_column_id_set = set(transform.column_ids)
        columns = (
            transform.aggregation_column_ids or df.collect_schema().names()
        )
        agg_columns = [
            column_id
            for column_id in columns
            if column_id not in group_by_column_id_set
        ]

        for column_id in agg_columns:
            agg_func = transform.aggregation
            if agg_func == "count":
                aggs.append(col(column_id).count().alias(f"{column_id}_count"))
            elif agg_func == "sum":
                aggs.append(col(column_id).sum().alias(f"{column_id}_sum"))
            elif agg_func == "mean":
                aggs.append(col(column_id).mean().alias(f"{column_id}_mean"))
            elif agg_func == "median":
                aggs.append(
                    col(column_id).median().alias(f"{column_id}_median")
                )
            elif agg_func == "min":
                aggs.append(col(column_id).min().alias(f"{column_id}_min"))
            elif agg_func == "max":
                aggs.append(col(column_id).max().alias(f"{column_id}_max"))
            else:
                assert_never(agg_func)

        # pandas can retain null groups when there are no columns to aggregate.
        if transform.drop_na:
            df = df.drop_nulls(subset=transform.column_ids)
        return df.group_by(transform.column_ids).agg(aggs)

    @staticmethod
    def handle_aggregate(
        df: DataFrame, transform: AggregateTransform
    ) -> DataFrame:
        selected_df = df.select(transform.column_ids)

        agg_list: list[Expr] = []
        for agg_func in transform.aggregations:
            for column_id in transform.column_ids:
                name = f"{column_id}_{agg_func}"
                if agg_func == "count":
                    agg_list.append(col(str(column_id)).count().alias(name))
                elif agg_func == "sum":
                    agg_list.append(col(str(column_id)).sum().alias(name))
                elif agg_func == "mean":
                    agg_list.append(col(str(column_id)).mean().alias(name))
                elif agg_func == "median":
                    agg_list.append(col(str(column_id)).median().alias(name))
                elif agg_func == "min":
                    agg_list.append(col(str(column_id)).min().alias(name))
                elif agg_func == "max":
                    agg_list.append(col(str(column_id)).max().alias(name))
                else:
                    assert_never(agg_func)

        return selected_df.select(agg_list)

    @staticmethod
    def handle_select_columns(
        df: DataFrame, transform: SelectColumnsTransform
    ) -> DataFrame:
        return df.select(transform.column_ids)

    @staticmethod
    def handle_shuffle_rows(
        df: DataFrame, transform: ShuffleRowsTransform
    ) -> DataFrame:
        # Note: narwhals sample requires collecting first for shuffle with seed
        collected_df, undo = collect_and_preserve_type(df)
        result = collected_df.sample(fraction=1, seed=transform.seed)
        return undo(result)

    @staticmethod
    def handle_sample_rows(
        df: DataFrame, transform: SampleRowsTransform
    ) -> DataFrame:
        # Note: narwhals sample requires collecting first for shuffle with seed
        collected_df, undo = collect_and_preserve_type(df)
        result = collected_df.sample(
            n=transform.n,
            seed=transform.seed,
            with_replacement=transform.replace,
        )
        return undo(result)

    @staticmethod
    @overload
    def handle_explode_columns(
        df: nw.DataFrame[Any], transform: ExplodeColumnsTransform
    ) -> nw.DataFrame[Any]: ...

    @staticmethod
    @overload
    def handle_explode_columns(
        df: DataFrame, transform: ExplodeColumnsTransform
    ) -> DataFrame: ...

    @staticmethod
    def handle_explode_columns(
        df: nw.DataFrame[Any] | DataFrame, transform: ExplodeColumnsTransform
    ) -> nw.DataFrame[Any] | DataFrame:
        native_df = df.to_native()
        if _is_polars_dataframe_or_lazyframe(native_df):
            # Polars 2 drops empty-list rows unless empty_as_null=True.
            # Narwhals >=2.23 sets these options, available since Polars 1.36.
            # Set them here too so older Narwhals preserves the same rows.
            if DependencyManager.polars.has_at_version(
                min_version=POLARS_EXPLICIT_EXPLODE_MIN_VERSION, quiet=True
            ):
                return nw.from_native(
                    native_df.explode(
                        transform.column_ids,
                        empty_as_null=True,
                        keep_nulls=True,
                    )
                )
        return df.explode(transform.column_ids)

    @staticmethod
    def handle_expand_dict(
        df: DataFrame, transform: ExpandDictTransform
    ) -> DataFrame:
        collected_df, undo = collect_and_preserve_type(df)
        native_df = collected_df.to_native()

        # Keep pandas handling fully pandas-native so mixed/object columns in
        # unrelated fields do not trigger Arrow coercion errors.
        if nw.dependencies.is_pandas_dataframe(native_df):
            import pandas as pd

            result_df = native_df.copy()
            columns = list(result_df.columns)
            column_index = columns.index(transform.column_id)

            def is_na_like(value: Any) -> bool:
                # is_scalar guards pd.isna, which returns an array for dicts.
                return pd.api.types.is_scalar(value) and bool(pd.isna(value))

            def normalise_empty_dict(value: Any) -> Any:
                return {} if is_na_like(value) else value

            column = result_df.pop(transform.column_id)
            if not all(
                isinstance(value, dict) or is_na_like(value)
                for value in column
            ):
                raise nw.exceptions.InvalidOperationError(
                    "Expand dict requires a struct-like column with named "
                    f"fields on this backend; got column "
                    f"'{transform.column_id}' with dtype {column.dtype!r}."
                )

            # Keep expansion shallow and replace top-level null/nan entries so
            # pandas and other backends agree on expand-dict behaviour.
            expanded = pd.json_normalize(
                column.map(normalise_empty_dict),  # type: ignore[arg-type]
                max_level=0,
            )
            duplicate_columns = sorted(
                set(result_df.columns) & set(expanded.columns)
            )
            if duplicate_columns:
                raise nw.exceptions.InvalidOperationError(
                    "Cannot expand dict because it would duplicate existing "
                    f"columns: {duplicate_columns}"
                )
            expanded.index = result_df.index
            field_names = list(expanded.columns)
            new_order = (
                columns[:column_index]
                + field_names
                + columns[column_index + 1 :]
            )
            return undo(nw.from_native(result_df.join(expanded)[new_order]))

        schema = collected_df.collect_schema()
        dtype = schema.get(transform.column_id)
        if isinstance(dtype, nw.Struct):
            fields = dtype.fields
            field_names = [field.name for field in fields]
            columns = schema.names()
            column_index = columns.index(transform.column_id)
            expanded_columns = (
                columns[:column_index]
                + field_names
                + columns[column_index + 1 :]
            )
            duplicate_columns = sorted(
                (set(columns) - {transform.column_id}) & set(field_names)
            )
            if duplicate_columns:
                raise nw.exceptions.InvalidOperationError(
                    "Cannot expand dict because it would duplicate existing "
                    f"columns: {duplicate_columns}"
                )
            return undo(
                collected_df.with_columns(
                    [
                        nw.col(transform.column_id)
                        .struct.field(field_name)
                        .alias(field_name)
                        for field_name in field_names
                    ]
                )
                .drop(transform.column_id)
                .select(expanded_columns)
            )

        raise nw.exceptions.InvalidOperationError(
            "Expand dict requires a struct-like column with named fields on "
            f"this backend; got column '{transform.column_id}' with dtype "
            f"{dtype!r}."
        )

    @staticmethod
    def handle_unique(df: DataFrame, transform: UniqueTransform) -> DataFrame:
        keep = transform.keep
        if keep == "any" or keep == "none":
            return df.unique(subset=transform.column_ids, keep=keep)
        if keep == "first" or keep == "last":
            # Narwhals needs an eager frame to preserve input order.
            frame = df.collect()
            if (
                frame.implementation is nw.Implementation.PYARROW
                and not DependencyManager.narwhals.has_at_version(
                    min_version="2.29.0", quiet=True
                )
            ):
                # Older Narwhals ignores maintain_order on PyArrow.
                index = "__marimo_row_index"
                while index in frame.columns:
                    index += "_"
                return (
                    frame.with_row_index(index)
                    .unique(
                        subset=transform.column_ids or frame.columns, keep=keep
                    )
                    .sort(index)
                    .drop(index)
                    .lazy()
                )
            return frame.unique(
                subset=transform.column_ids, keep=keep, maintain_order=True
            ).lazy()
        assert_never(keep)

    @staticmethod
    def handle_pivot(df: DataFrame, transform: PivotTransform) -> DataFrame:
        # Since ibis does not have a native pivot, and pivot is not supported for LazyFrame
        # we implement it manually
        # pivot results are also highly inconsistent across backends, so we standardize the output here

        if not transform.index_column_ids and not transform.value_column_ids:
            raise nw.exceptions.InvalidOperationError(
                "Pivot transform requires at least one index column and or value column."
            )

        columns = df.collect_schema().names()
        if not transform.index_column_ids:
            index_columns = list(
                filter(
                    lambda col: (
                        col not in transform.column_ids
                        and col not in transform.value_column_ids
                    ),
                    columns,
                )
            )
        else:
            index_columns = transform.index_column_ids

        if not transform.value_column_ids:
            value_columns = list(
                filter(
                    lambda col: (
                        col not in transform.column_ids
                        and col not in transform.index_column_ids
                    ),
                    columns,
                )
            )
        else:
            value_columns = transform.value_column_ids

        raw_pivot_columns = (
            df.select(*transform.column_ids)
            .unique()
            .sort(by=transform.column_ids)
            .collect()
        )

        rows = raw_pivot_columns.rows()
        if df.implementation.is_pandas():
            # pandas can return distinct None, NaN and NA labels for one group.
            nulls = raw_pivot_columns.select(nw.all().is_null())
            rows = list(
                dict.fromkeys(
                    tuple(
                        None if missing else value
                        for value, missing in zip(row, flags, strict=True)
                    )
                    for row, flags in zip(rows, nulls.rows(), strict=True)
                )
            )

        # Narwhals joins do not match nulls. Dense ranks start at one, so zero
        # can represent missing keys without changing the original index.
        join_keys = list(index_columns)
        temporary = []
        counts = (
            df.select(nw.col(*index_columns).null_count()).collect().row(0)
        )
        for i, count in enumerate(counts):
            if count:
                key = f"__marimo_pivot_{i}"
                while key in columns:
                    key += "_"
                index = nw.col(index_columns[i])
                # pandas 2 can assign nulls the same rank as False.
                df = df.with_columns(
                    nw.when(index.is_null())
                    .then(0)
                    .otherwise(index.rank("dense"))
                    .alias(key)
                )
                join_keys[i] = key
                temporary.append(key)

        result = df.select(*index_columns, *temporary).unique(subset=join_keys)
        fields = [(col, *row) for row in rows for col in value_columns]
        names = iter(
            _pivot_names(fields, index_columns, transform.aggregation)
        )

        # Python datetimes truncate nanoseconds. Use the original precision for
        # comparisons and the Python values only for display names.
        keys = [nw.col(key) for key in transform.column_ids]
        if df.implementation.is_polars():
            ns_keys = {
                key
                for key, dtype in raw_pivot_columns.schema.items()
                if isinstance(dtype, nw.Datetime) and dtype.time_unit == "ns"
            }
            if ns_keys:
                keys = [
                    nw.col(key).cast(nw.Int64)
                    if key in ns_keys
                    else nw.col(key)
                    for key in transform.column_ids
                ]
                rows = raw_pivot_columns.select(*keys).rows()

        for row in rows:
            mask = nw.all_horizontal(
                [
                    key.is_null() if value is None else key == value
                    for key, value in zip(keys, row, strict=True)
                ],
                ignore_nulls=False,
            )
            aggs = []
            for value_column in value_columns:
                expr = nw.col(value_column).alias(next(names))
                if transform.aggregation == "count":
                    aggs.append(expr.len())
                elif transform.aggregation == "sum":
                    aggs.append(expr.sum())
                elif transform.aggregation == "mean":
                    aggs.append(expr.mean())
                elif transform.aggregation == "median":
                    aggs.append(expr.median())
                elif transform.aggregation == "min":
                    aggs.append(expr.min())
                elif transform.aggregation == "max":
                    aggs.append(expr.max())
                else:
                    raise ValueError(
                        f"Unsupported aggregation function: {transform.aggregation}"
                    )

            part = df.filter(mask).group_by(*join_keys).agg(*aggs)
            result = result.join(part, on=join_keys, how="left")

        if temporary:
            result = result.drop(*temporary)
        if transform.aggregation in {"count", "sum"}:
            result = result.with_columns(
                nw.exclude(*index_columns).fill_null(0)
            )
        return result.sort(by=index_columns)

    @staticmethod
    def as_python_code(
        df: DataFrame,
        df_name: str,
        columns: list[str],
        transforms: list[Transform],
        *,
        filter_schemas: dict[int, Schema] | None = None,
    ) -> str | None:
        native_df = df.to_native()
        if nw.dependencies.is_pandas_dataframe(native_df):
            printer = python_print_pandas
        elif _is_polars_dataframe_or_lazyframe(native_df):
            printer = python_print_polars
        elif df.implementation.is_pyarrow() or df.implementation.is_duckdb():
            if filter_schemas is None:
                filter_schemas = dict.fromkeys(
                    range(len(transforms)), df.collect_schema()
                )
            return python_print_narwhals(df_name, transforms, filter_schemas)
        else:
            printer = python_print_ibis
        return python_print_transforms(df_name, columns, transforms, printer)

    @staticmethod
    def as_sql_code(transformed_df: DataFrame) -> str | None:
        native_df = transformed_df.to_native()
        if nw.dependencies.is_ibis_table(native_df):
            import ibis  # type: ignore[import-not-found]

            try:
                return str(ibis.to_sql(native_df))
            except Exception:
                # In case it is not a SQL backend
                return None
        return None


def _is_polars_dataframe_or_lazyframe(
    df: Any,
) -> TypeIs[pl.DataFrame | pl.LazyFrame]:
    return nw.dependencies.is_polars_dataframe(
        df
    ) or nw.dependencies.is_polars_lazyframe(df)
