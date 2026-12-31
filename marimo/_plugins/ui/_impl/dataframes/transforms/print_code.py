# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import datetime
import math
from decimal import Decimal
from functools import partial
from typing import TYPE_CHECKING, Any, Literal, assert_never

from marimo._plugins.ui._impl.dataframes.transforms.types import (
    FilterCondition,
    FilterGroup,
    RangeValue,
    Transform,
    TransformType,
    ibis_decimal_literal,
    split_membership_values,
    temporal_filter_type,
)

POLARS_EXPLICIT_EXPLODE_MIN_VERSION = "1.36.0"

if TYPE_CHECKING:
    from collections.abc import Callable

    from marimo._plugins.ui._impl.dataframes.transforms.types import (
        Operator,
        RangeBound,
    )
    from marimo._utils.narwhals_utils import FrameSchema


def python_print_transforms(
    df_name: str,
    all_columns: list[str],
    transforms: list[Transform],
    print_transform: Callable[[str, list[str], Transform], str],
) -> str:
    df_next_name = f"{df_name}_next"
    strs = [f"{df_next_name} = {df_name}"]
    for transform in transforms:
        if transform.type == TransformType.FILTER_ROWS and _has_decimal(
            transform.where
        ):
            module = (
                "ibis" if print_transform is python_print_ibis else "decimal"
            )
            statement = (
                f"import {module} as {_module_alias(module, df_next_name)}"
            )
            if statement not in strs:
                strs.append(statement)
        strs.append(
            f"{df_next_name} = {print_transform(df_next_name, all_columns, transform)}"
        )
    return "\n".join(strs)


def _module_alias(module: str, result_name: str) -> str:
    # The input frame can itself be named _decimal or _ibis.
    return (
        f"_{module}_mod" if result_name == f"_{module}_next" else f"_{module}"
    )


def _has_decimal(value: object) -> bool:
    if isinstance(value, FilterGroup):
        return any(_has_decimal(child) for child in value.children)
    if isinstance(value, FilterCondition):
        value = value.value
    if isinstance(value, RangeValue):
        value = value.min
    if isinstance(value, tuple):
        return any(isinstance(item, Decimal) for item in value)
    return isinstance(value, Decimal)


def _filter_expression(
    group: FilterGroup,
    predicate: Callable[[FilterCondition], str | None],
    *,
    remove: bool = False,
) -> str | None:
    parts = []
    for child in group.children:
        part = (
            _filter_expression(child, predicate)
            if isinstance(child, FilterGroup)
            else predicate(child)
        )
        if part is None:
            return None
        if part:
            parts.append(part)
    if not parts:
        return ""
    separator = " & " if group.operator == "and" else " | "
    expr = (
        parts[0]
        if len(parts) == 1
        else separator.join(f"({part})" for part in parts)
    )
    return f"~({expr})" if group.negate != remove else expr


def _comparison_or_membership(
    node: FilterCondition,
    column: str,
    backend: Literal["pandas", "polars", "ibis", "narwhals"],
    result_name: str,
) -> str | None:
    decimal = _has_decimal(node.value) or backend == "narwhals"
    if not decimal and node.operator not in ("in", "not_in"):
        return None
    alias = _module_alias(
        "ibis" if backend == "ibis" else "decimal", result_name
    )

    def literal(value: object) -> str:
        if not decimal:
            if isinstance(value, float) and not math.isfinite(value):
                return f"float({str(value)!r})"
            return repr(value)
        if value is None:
            return "None"
        if backend == "ibis":
            assert isinstance(value, Decimal)
            text, dtype = ibis_decimal_literal(value)
            return f"{alias}.literal({text!r}).cast({dtype!r})"
        return f"{alias}.Decimal({str(value)!r})"

    value = node.value
    if op := _comparison_operator(node.comparison_operator):
        return f"({column} {op} {literal(value)})"
    if isinstance(value, RangeValue):
        low, high = literal(value.min), literal(value.max)
        if node.negate:
            return f"(({column} < {low}) | ({column} > {high}))"
        return f"(({column} >= {low}) & ({column} <= {high}))"

    values, includes_null = split_membership_values(value)
    null = {"pandas": "isna", "ibis": "isnull"}.get(backend, "is_null")
    is_null = f"{column}.{null}()"
    if not values:
        matches = is_null if includes_null else f"({is_null} & False)"
    else:
        items = [literal(v) for v in values]
        if decimal and backend == "polars":
            comparisons = ", ".join(f"{column} == {item}" for item in items)
            matches = f"pl.any_horizontal({comparisons})"
        else:
            method = "isin" if backend in ("pandas", "ibis") else "is_in"
            matches = f"{column}.{method}([{', '.join(items)}])"
        if backend != "pandas":
            matches += ".fill_null(False)"
        if includes_null:
            matches = f"({matches} | {is_null})"
    return f"~{matches}" if node.comparison_operator == "not_in" else matches


def _comparison_operator(operator: Operator) -> str | None:
    if operator == "equals":
        return "=="
    if operator == "does_not_equal":
        return "!="
    if operator in {"==", "!=", ">", ">=", "<", "<="}:
        return operator
    return None


def _range_args(value: object, literal: Callable[[RangeBound], str]) -> str:
    if not isinstance(value, RangeValue):
        raise ValueError(f"between requires RangeValue, got {type(value)}")
    return f"{literal(value.min)}, {literal(value.max)}"


def _pandas_comparison_literal(value: object) -> str:
    if isinstance(value, datetime.datetime):
        return f'pd.Timestamp("{value.isoformat()}")'
    if isinstance(value, datetime.date):
        return f'pd.Timestamp("{value.isoformat()}").date()'
    if isinstance(value, datetime.time):
        return f'pd.Timestamp("{value.isoformat()}").timetz()'
    return _as_literal(value)


def _pivot_names_code(index_columns: str, aggregation: str) -> str:
    # Keep the flattened column names in sync with handlers._pivot_names.
    return f"""_names = [""] * len(_rows)
_used = set({index_columns})
for _i, _row in sorted(enumerate(_rows), key=lambda item: (None in item[1], repr(item[1]))):
    _name = "_".join(map(str, _row))
    while _name + "_{aggregation}" in _used:
        _name += "_"
    _names[_i] = _name + "_{aggregation}"
    _used.add(_names[_i])"""


def _check_expanded_columns_code(
    df_name: str, column_id: str, fields: str
) -> str:
    return f"""_duplicates = sorted((set({df_name}.columns) - {{{column_id}}}) & set({fields}))
if _duplicates:
    raise ValueError(f"Cannot expand dict because it would duplicate existing columns: {{_duplicates}}")"""


def python_print_pandas(
    df_name: str, all_columns: list[str], transform: Transform
) -> str:
    def generate_where_clause(where: FilterCondition) -> str:
        column_id, operator, value = (
            where.column_id,
            where.operator,
            where.value,
        )
        col = f"{df_name}[{_as_literal(column_id)}]"

        result: str
        if predicate := _comparison_or_membership(
            where, col, "pandas", df_name
        ):
            return predicate
        if op := _comparison_operator(operator):
            result = f"{col} {op} {_pandas_comparison_literal(value)}"
        elif operator == "contains":
            result = f'{col}.fillna("").str.contains({_as_literal(value)}, regex=False)'
        elif operator == "regex":
            result = f'{col}.fillna("").str.contains({_as_literal(value)}, regex=True)'
        elif operator == "starts_with":
            result = f'{col}.fillna("").str.startswith({_as_literal(value)})'
        elif operator == "ends_with":
            result = f'{col}.fillna("").str.endswith({_as_literal(value)})'
        elif operator == "is_null":
            result = f"{col}.isna()"
        elif operator == "is_not_null":
            result = f"{col}.notna()"
        elif operator == "is_true":
            result = f"{col}.eq(True)"
        elif operator == "is_false":
            result = f"{col}.eq(False)"
        elif operator == "between":
            args = _range_args(value, _pandas_comparison_literal)
            result = f"{col}.between({args})"
        elif operator == "is_empty":
            result = f"(({col} == '') & {col}.notna())"
        else:
            raise ValueError(f"Unknown operator: {operator}")

        if where.negate:
            result = f"~({result})"
            if operator in {"contains", "regex", "starts_with", "ends_with"}:
                result = f"({result} & {col}.notna())"

        return result

    if transform.type == TransformType.COLUMN_CONVERSION:
        column_id, data_type, errors = (
            transform.column_id,
            transform.data_type,
            transform.errors,
        )
        return f'{df_name}\n{df_name}[{_as_literal(column_id)}] = {df_name}[{_as_literal(column_id)}].astype("{data_type}", errors="{errors}")'

    elif transform.type == TransformType.RENAME_COLUMN:
        column_id, new_column_id = (
            transform.column_id,
            transform.new_column_id,
        )
        return f"{df_name}.rename(columns={{{_as_literal(column_id)}: {_as_literal(new_column_id)}}})"

    elif transform.type == TransformType.SORT_COLUMN:
        column_id, ascending, na_position = (
            transform.column_id,
            transform.ascending,
            transform.na_position,
        )
        args = _args_list(
            f"by={_as_literal(column_id)}",
            f"ascending={ascending}",
            f"na_position={_as_literal(na_position)}",
        )
        return f"{df_name}.sort_values({args})"

    elif transform.type == TransformType.FILTER_ROWS:
        expression = _filter_expression(
            transform.where,
            generate_where_clause,
            remove=transform.operation == "remove_rows",
        )
        return f"{df_name}[{expression}]" if expression else df_name

    elif transform.type == TransformType.AGGREGATE:
        column_ids, aggregations = (
            transform.column_ids,
            transform.aggregations,
        )
        if not column_ids:
            return f"{df_name}.agg({_list_of_strings(aggregations)})"
        # Generate code that matches narwhals behavior: columns named like 'column_agg'
        # Use pd.DataFrame to create a single-row dataframe with proper column names
        agg_parts = []
        for agg in aggregations:
            for col in column_ids:
                agg_parts.append(
                    f"{_as_literal(f'{col}_{agg}')}: [{df_name}[{_as_literal(col)}].{agg}()]"
                )
        return f"pd.DataFrame({{{', '.join(agg_parts)}}})"

    elif transform.type == TransformType.GROUP_BY:
        column_ids, aggregation, drop_na = (
            transform.column_ids,
            transform.aggregation,
            transform.drop_na,
        )
        # Use explicit aggregation columns if provided, otherwise all except group-by columns
        # Filter out group-by columns from aggregation columns to match narwhals behavior
        group_by_column_id_set = set(column_ids)
        if transform.aggregation_column_ids:
            aggregation_columns = [
                col
                for col in transform.aggregation_column_ids
                if col not in group_by_column_id_set
            ]
        else:
            aggregation_columns = [
                col for col in all_columns if col not in group_by_column_id_set
            ]
        args = _args_list(_list_of_strings(column_ids), f"dropna={drop_na}")
        group_by = f"{df_name}.groupby({args})"
        # Narwhals adds suffixes to aggregated columns like 'column_count'
        # We need to replicate this behavior by using agg() with explicit column names
        if aggregation == "count":
            agg_func = "count"
        elif aggregation == "sum":
            agg_func = "sum"
        elif aggregation == "mean":
            agg_func = "mean"
        elif aggregation == "median":
            agg_func = "median"
        elif aggregation == "min":
            agg_func = "min"
        elif aggregation == "max":
            agg_func = "max"
        else:
            assert_never(aggregation)

        # If aggregation_columns is empty after filtering, just return unique grouped columns
        # This matches narwhals behavior when agg() is called with empty list
        if not aggregation_columns:
            keys = f"{df_name}[{_list_of_strings(column_ids)}]"
            if drop_na:
                keys += ".dropna()"
            return f"{keys}.drop_duplicates().reset_index(drop=True)"

        # If specific aggregation columns are provided, only aggregate those and rename explicitly.
        agg_dict = ", ".join(
            f"{_as_literal(f'{col}_{aggregation}')} : ({_as_literal(col)}, {_as_literal(agg_func)})"
            for col in aggregation_columns
        )
        return f"{group_by}.agg(**{{{agg_dict}}}).reset_index()"

    elif transform.type == TransformType.SELECT_COLUMNS:
        column_ids = transform.column_ids
        if not column_ids:
            return df_name
        return (
            f"{df_name}[{_as_literal(column_ids[0])}]"
            if len(column_ids) == 1
            else f"{df_name}[{_list_of_strings(column_ids)}]"
        )

    elif transform.type == TransformType.SAMPLE_ROWS:
        n = transform.n
        return f"{df_name}.sample(n={n})"

    elif transform.type == TransformType.SHUFFLE_ROWS:
        return f"{df_name}.sample(frac=1)"

    elif transform.type == TransformType.EXPLODE_COLUMNS:
        column_ids = transform.column_ids
        return f"{df_name}.explode({_list_of_strings(column_ids)})"

    elif transform.type == TransformType.EXPAND_DICT:
        column_id = repr(transform.column_id)
        error = f"Expected dictionaries or nulls in column {column_id}"
        check = _check_expanded_columns_code(
            df_name, column_id, "_expanded.columns"
        )
        return f"""{df_name}
_dict_index = {df_name}.columns.get_loc({column_id})
_records = []
for _value in {df_name}[{column_id}]:
    if isinstance(_value, dict):
        _records.append(_value)
    elif pd.api.types.is_scalar(_value) and pd.isna(_value):
        _records.append({{}})
    else:
        raise ValueError({error!r})
_expanded = pd.json_normalize(_records, max_level=0)
{check}
_expanded.index = {df_name}.index
{df_name} = pd.concat([
    {df_name}.iloc[:, :_dict_index],
    _expanded,
    {df_name}.iloc[:, _dict_index + 1:],
], axis=1)"""

    elif transform.type == TransformType.UNIQUE:
        column_ids = transform.column_ids
        # pandas uses False instead of "none", and "any" maps to "first"
        keep = {"none": "False", "any": '"first"'}.get(
            transform.keep, _as_literal(transform.keep)
        )
        return f"{df_name}.drop_duplicates({_list_of_strings(column_ids)}, keep={keep})"

    elif transform.type == TransformType.PIVOT:
        if not transform.index_column_ids:
            index_columns = _list_of_strings(
                list(
                    filter(
                        lambda col: (
                            col not in transform.column_ids
                            and col not in transform.value_column_ids
                        ),
                        all_columns,
                    )
                )
            )
        else:
            index_columns = _list_of_strings(transform.index_column_ids)

        if not transform.value_column_ids:
            value_columns = _list_of_strings(
                list(
                    filter(
                        lambda col: (
                            col not in transform.column_ids
                            and col not in transform.index_column_ids
                        ),
                        all_columns,
                    )
                )
            )
        else:
            value_columns = _list_of_strings(transform.value_column_ids)
        labels = _list_of_strings(transform.column_ids)
        agg_func = transform.aggregation

        # pivot_table(dropna=False) creates a Cartesian product of multi-key axes.
        pivot_agg = "len" if agg_func == "count" else _as_literal(agg_func)
        fill = ".fillna(0)" if agg_func in ("count", "sum") else ""
        # Group nullable object integers by category codes to avoid float coercion.
        pivot_code = (
            f"{df_name}.copy(deep=False)\n"
            "_restore = {}\n"
            f"for _key in {index_columns} + {labels}:\n"
            f"    _s = {df_name}[_key]\n"
            '    if _s.dtype == object and _s.hasnans and pd.api.types.infer_dtype(_s) == "integer":\n'
            f'        {df_name}[_key] = _s.astype("category")\n'
            f"        if _key in {index_columns}:\n"
            "            _restore[_key] = object\n"
            f"{df_name} = {df_name}.groupby({index_columns} + {labels}, dropna=False, observed=True)"
            f"[{value_columns}].agg({pivot_agg}).unstack({labels}){fill}"
        )
        flatten_columns_code = (
            f"_keys = {df_name}.columns.to_frame(index=False).astype(object)\n"
            "_rows = _keys.where(_keys.notna(), None).itertuples(index=False, name=None)\n"
            "_rows = list(_rows)\n"
            f"{_pivot_names_code(index_columns, agg_func)}\n"
            f"{df_name}.columns = _names"
        )
        reset_index_code = (
            f"{df_name} = {df_name}.reset_index().astype(_restore)"
            f'.sort_values({index_columns}, na_position="first", ignore_index=True)'
        )
        return f"{pivot_code}\n{flatten_columns_code}\n{reset_index_code}"

    assert_never(transform.type)


def _polars_comparison_literal(value: object) -> str:
    if isinstance(value, datetime.datetime):
        zone = 'time_zone="UTC"' if value.tzinfo else ""
        return f'pl.lit("{value.isoformat()}").str.to_datetime({zone})'
    if isinstance(value, datetime.date):
        return f"pl.date({value.year}, {value.month}, {value.day})"
    if isinstance(value, datetime.time):
        return f"pl.time({value.hour}, {value.minute}, {value.second}, {value.microsecond})"
    if isinstance(value, str):
        # is_between interprets bare strings as column names.
        return f"pl.lit({_as_literal(value)})"
    return _as_literal(value)


def python_print_polars(
    df_name: str, all_columns: list[str], transform: Transform
) -> str:
    def generate_where_clause_polars(where: FilterCondition) -> str:
        column_id, operator, value = (
            where.column_id,
            where.operator,
            where.value,
        )
        col = f"pl.col({_as_literal(column_id)})"

        result: str
        if predicate := _comparison_or_membership(
            where, col, "polars", df_name
        ):
            return predicate
        if op := _comparison_operator(operator):
            result = f"{col} {op} {_polars_comparison_literal(value)}"
        elif operator == "contains":
            result = f'{col}.fill_null("").str.contains({_as_literal(value)}, literal=True)'
        elif operator == "regex":
            result = f'{col}.fill_null("").str.contains({_as_literal(value)}, literal=False)'
        elif operator == "starts_with":
            result = (
                f'{col}.fill_null("").str.starts_with({_as_literal(value)})'
            )
        elif operator == "ends_with":
            result = f'{col}.fill_null("").str.ends_with({_as_literal(value)})'
        elif operator == "is_null":
            result = f"{col}.is_null()"
        elif operator == "is_not_null":
            result = f"{col}.is_not_null()"
        elif operator == "is_true":
            result = f"{col} == True"
        elif operator == "is_false":
            result = f"{col} == False"
        elif operator == "between":
            args = _range_args(value, _polars_comparison_literal)
            result = f"{col}.is_between({args})"
        elif operator == "is_empty":
            result = f'(({col} == "") & {col}.is_not_null())'
        else:
            raise ValueError(f"Unknown operator: {operator}")

        if where.negate:
            result = f"~({result})"
            if operator in {"contains", "regex", "starts_with", "ends_with"}:
                result = f"({result} & {col}.is_not_null())"

        return result

    if transform.type == TransformType.COLUMN_CONVERSION:
        column = repr(transform.column_id)
        selector = repr(transform.polars_selector)
        lines = [df_name]
        if selector != column:
            message = f"Column {transform.column_id!r} not found"
            lines.extend(
                [
                    f"if {column} not in {df_name}.collect_schema():",
                    f"    raise pl.exceptions.ColumnNotFoundError({message!r})",
                ]
            )
        dtype = type(transform.narwhals_dtype).__name__
        strict = transform.errors == "raise"
        expression = f"pl.col({selector})"
        if dtype == "Boolean" and not strict:
            expression = (
                f"(pl.selectors.matches({selector}) & "
                "(pl.selectors.numeric() | pl.selectors.by_dtype(pl.Null)))"
            )
        cast = f"{df_name}.with_columns({expression}.cast(pl.{dtype}, strict={strict}))"
        if dtype in ("Date", "Datetime"):
            parser = "to_date" if dtype == "Date" else "to_datetime"
            lines.extend(
                [
                    f"if {df_name}.collect_schema().get({column}) == pl.String:",
                    f"    {df_name} = {df_name}.with_columns({expression}.str.{parser}(strict={strict}))",
                    "else:",
                    f"    {df_name} = {cast}",
                ]
            )
        elif selector != column:
            lines.append(f"{df_name} = {cast}")
        else:
            return cast
        return "\n".join(lines)

    elif transform.type == TransformType.RENAME_COLUMN:
        column_id, new_column_id = (
            transform.column_id,
            transform.new_column_id,
        )
        # Update column names in place
        all_columns[:] = [
            str(new_column_id) if col == column_id else col
            for col in all_columns
        ]
        return f"{df_name}.rename({{{_as_literal(column_id)}: {_as_literal(new_column_id)}}})"

    elif transform.type == TransformType.SORT_COLUMN:
        column_id, ascending, na_position = (
            transform.column_id,
            transform.ascending,
            transform.na_position,
        )
        return f"{df_name}.sort({_as_literal(column_id)}, descending={not ascending}, nulls_last={na_position == 'last'})"

    elif transform.type == TransformType.FILTER_ROWS:
        filter_expr = _filter_expression(
            transform.where,
            generate_where_clause_polars,
            remove=transform.operation == "remove_rows",
        )
        return f"{df_name}.filter({filter_expr})" if filter_expr else df_name

    elif transform.type == TransformType.AGGREGATE:
        column_ids, aggregations = transform.column_ids, transform.aggregations
        # Build aggregation expressions that match narwhals behavior
        # Each column/aggregation combination produces a column named "column_agg"
        agg_exprs = []
        for agg_func in aggregations:
            for column_id in column_ids:
                agg_exprs.append(
                    f"pl.col({_as_literal(column_id)}).{agg_func}().alias({_as_literal(f'{column_id}_{agg_func}')})"
                )
        return f"{df_name}.select([{', '.join(agg_exprs)}])"

    elif transform.type == TransformType.GROUP_BY:
        column_ids, aggregation = transform.column_ids, transform.aggregation
        columns = transform.aggregation_column_ids or all_columns
        aggregation_columns = [col for col in columns if col not in column_ids]
        aggs: list[str] = []
        # Use _as_literal to properly escape column names
        for column_id in aggregation_columns:
            col_ref = _as_literal(column_id)
            agg_alias = f"{column_id}_{aggregation}"
            if aggregation == "count":
                aggs.append(
                    f"pl.col({col_ref}).count().alias({_as_literal(agg_alias)})"
                )
            elif aggregation == "sum":
                aggs.append(
                    f"pl.col({col_ref}).sum().alias({_as_literal(agg_alias)})"
                )
            elif aggregation == "mean":
                aggs.append(
                    f"pl.col({col_ref}).mean().alias({_as_literal(agg_alias)})"
                )
            elif aggregation == "median":
                aggs.append(
                    f"pl.col({col_ref}).median().alias({_as_literal(agg_alias)})"
                )
            elif aggregation == "min":
                aggs.append(
                    f"pl.col({col_ref}).min().alias({_as_literal(agg_alias)})"
                )
            elif aggregation == "max":
                aggs.append(
                    f"pl.col({col_ref}).max().alias({_as_literal(agg_alias)})"
                )
        if transform.drop_na:
            df_name = (
                f"{df_name}.drop_nulls(subset={_list_of_strings(column_ids)})"
            )
        group_cols = [f"pl.col({_as_literal(col)})" for col in column_ids]
        return f"{df_name}.group_by([{', '.join(group_cols)}], maintain_order=True).agg([{', '.join(aggs)}])"

    elif transform.type == TransformType.SELECT_COLUMNS:
        column_ids = transform.column_ids
        # Update columns in place for subsequent transforms
        all_columns[:] = [str(col) for col in column_ids]
        return f"{df_name}.select({_list_of_strings(column_ids)})"

    elif transform.type == TransformType.SAMPLE_ROWS:
        return (
            f"{df_name}.sample(n={transform.n}, seed={transform.seed}, "
            f"with_replacement={transform.replace})"
        )

    elif transform.type == TransformType.SHUFFLE_ROWS:
        return f"{df_name}.sample(fraction=1.0, shuffle=True)"

    elif transform.type == TransformType.EXPLODE_COLUMNS:
        column_ids = transform.column_ids
        explode_columns = _list_of_strings(column_ids)
        explode_min_version = tuple(
            map(int, POLARS_EXPLICIT_EXPLODE_MIN_VERSION.split(".")[:2])
        )
        return "\n".join(
            [
                df_name,
                f'if tuple(map(int, pl.__version__.split(".")[:2])) >= {explode_min_version}:',
                f"    {df_name} = {df_name}.explode({explode_columns}, empty_as_null=True, keep_nulls=True)",
                "else:",
                f"    {df_name} = {df_name}.explode({explode_columns})",
            ]
        )

    elif transform.type == TransformType.EXPAND_DICT:
        column_id = repr(transform.column_id)
        return f"{df_name}.unnest({column_id})"

    elif transform.type == TransformType.UNIQUE:
        column_ids = transform.column_ids
        args = _args_list(
            f"subset={_list_of_strings(column_ids)}",
            f"keep={_as_literal(transform.keep)}",
            "maintain_order=True"
            if transform.keep in ("first", "last")
            else "",
        )
        return f"{df_name}.unique({args})"

    elif transform.type == TransformType.PIVOT:
        if not transform.index_column_ids:
            index_column_ids = _list_of_strings(
                list(
                    filter(
                        lambda col: (
                            col not in transform.column_ids
                            and col not in transform.value_column_ids
                        ),
                        all_columns,
                    )
                )
            )
        else:
            index_column_ids = _list_of_strings(transform.index_column_ids)

        if not transform.value_column_ids:
            value_column_ids = _list_of_strings(
                list(
                    filter(
                        lambda col: (
                            col not in transform.column_ids
                            and col not in transform.index_column_ids
                        ),
                        all_columns,
                    )
                )
            )
        else:
            value_column_ids = _list_of_strings(transform.value_column_ids)

        labels = _list_of_strings(transform.column_ids)
        agg = (
            "len"
            if transform.aggregation == "count"
            else transform.aggregation
        )
        # Aggregate directly into the final names: native pivot labels can
        # collide with index names before a rename can disambiguate them.
        return "\n".join(
            [
                df_name,
                f"_keys = {df_name}.select({labels}).unique().sort({labels})",
                f"_rows = [(_col, *_row) for _row in _keys.rows() for _col in {value_column_ids}]",
                _pivot_names_code(index_column_ids, transform.aggregation),
                "_names = iter(_names)",
                "_aggs = []",
                "for _i in range(_keys.height):",
                "    _mask = pl.lit(True)",
                f"    for _key in {labels}:",
                "        _value = pl.lit(_keys[_key]).get(_i)",
                "        _mask &= pl.col(_key).eq_missing(_value)",
                f"    for _col in {value_column_ids}:",
                f"        _expr = pl.col(_col).filter(_mask).{agg}()",
                "        _aggs.append(_expr.alias(next(_names)))",
                f"{df_name} = {df_name}.group_by({index_column_ids}).agg(_aggs).sort({index_column_ids})",
            ]
        )

    assert_never(transform.type)


def python_print_narwhals(
    df_name: str,
    transforms: list[Transform],
    filter_schemas: dict[int, FrameSchema],
) -> str | None:
    """Print comparisons and projections for PyArrow tables and DuckDB relations."""
    imports: set[str] = set()
    nw_alias = "_narwhals" if df_name == "_nw" else "_nw"
    dt_alias = "_datetime" if df_name == "_dt" else "_dt"

    def predicate(node: FilterCondition, schema: FrameSchema) -> str | None:
        op = _comparison_operator(node.comparison_operator)
        column = f"{nw_alias}.col({node.column_id!r})"
        value = repr(node.value)
        dtype = schema.get(node.column_id)
        if (
            dtype is not None
            and dtype.is_decimal()
            and (op or node.operator in ("in", "not_in", "between"))
        ):
            imports.add(f"import decimal as {_module_alias('decimal', name)}")
            return _comparison_or_membership(node, column, "narwhals", name)
        if op is None:
            return None
        temporal = temporal_filter_type(dtype)
        if temporal and node.value is not None:
            imports.add(f"import datetime as {dt_alias}")
            value = f"{dt_alias}.{temporal.__name__}.fromisoformat({str(node.value)!r})"
        return f"({column} {op} {value})"

    name = f"{df_name}_next"
    lines = [f"{name} = {df_name}"]
    for index, transform in enumerate(transforms):
        if transform.type == TransformType.FILTER_ROWS:
            schema = filter_schemas.get(index)
            if schema is None:
                return None
            expr = _filter_expression(
                transform.where,
                partial(predicate, schema=schema),
                remove=transform.operation == "remove_rows",
            )
            if expr == "":
                continue
            if expr is None:
                return None
            method = f"filter({expr})"
        elif transform.type == TransformType.SELECT_COLUMNS:
            method = f"select({transform.column_ids!r})"
        else:
            return None
        imports.add(f"import narwhals.stable.v2 as {nw_alias}")
        lines.append(
            f"{name} = {nw_alias}.from_native({name}).{method}.to_native()"
        )
    return "\n".join([*sorted(imports), *lines])


def python_print_ibis(
    df_name: str, all_columns: list[str], transform: Transform
) -> str:
    def generate_where_clause(where: FilterCondition) -> str:
        column_id, operator, value = (
            where.column_id,
            where.operator,
            where.value,
        )
        col = f"{df_name}[{_as_literal(column_id)}]"

        result: str
        if predicate := _comparison_or_membership(where, col, "ibis", df_name):
            return predicate
        if operator == "==" or operator == "equals":
            result = f"({col} == {_as_literal(value)})"
        elif operator == "!=" or operator == "does_not_equal":
            result = f"({col} != {_as_literal(value)})"
        elif operator in [">", ">=", "<", "<="]:
            result = f"({col} {operator} {_as_literal(value)})"
        elif operator == "contains":
            result = f'({col}.fill_null("").contains({_as_literal(value)}))'
        elif operator == "regex":
            result = f'({col}.fill_null("").re_search({_as_literal(value)}))'
        elif operator == "starts_with":
            result = f'({col}.fill_null("").startswith({_as_literal(value)}))'
        elif operator == "ends_with":
            result = f'({col}.fill_null("").endswith({_as_literal(value)}))'
        elif operator == "is_null":
            result = f"({col}.isnull())"
        elif operator == "is_not_null":
            result = f"({col}.notnull())"
        elif operator == "is_true":
            result = f"({col} == True)"
        elif operator == "is_false":
            result = f"({col} == False)"
        elif operator == "between":
            if isinstance(value, RangeValue):
                result = f"({col}.between({_as_literal(value.min)}, {_as_literal(value.max)}))"
            else:
                raise ValueError(
                    f"between requires RangeValue, got {type(value)}"
                )
        elif operator == "is_empty":
            result = f'(({col} == "") & {col}.notnull())'
        else:
            raise ValueError(f"Unknown operator: {operator}")

        if where.negate:
            result = f"~({result})"
            if operator in {"contains", "regex", "starts_with", "ends_with"}:
                result = f"({result} & {col}.notnull())"

        return result

    if transform.type == TransformType.COLUMN_CONVERSION:
        column_id, data_type, errors = (
            transform.column_id,
            transform.data_type,
            transform.errors,
        )
        transform_data_type = _as_literal(data_type).replace("_", "")
        if errors == "ignore":
            return (
                f"{df_name}.mutate("
                f"ibis.coalesce("
                f"{df_name}[{_as_literal(column_id)}].cast(ibis.dtype({transform_data_type})), "
                f"{df_name}[{_as_literal(column_id)}]"
                f").name({_as_literal(column_id)}))"
            )
        else:
            return (
                f"{df_name}.mutate("
                f"{df_name}[{_as_literal(column_id)}]"
                f".cast(ibis.dtype({transform_data_type}))"
                f".name({_as_literal(column_id)}))"
            )

    elif transform.type == TransformType.RENAME_COLUMN:
        column_id, new_column_id = transform.column_id, transform.new_column_id
        return f"{df_name}.rename({{{_as_literal(new_column_id)}: {_as_literal(column_id)}}})"

    elif transform.type == TransformType.SORT_COLUMN:
        column_id, ascending = transform.column_id, transform.ascending
        return f"{df_name}.order_by([{df_name}[{_as_literal(column_id)}].{'asc' if ascending else 'desc'}()])"

    elif transform.type == TransformType.FILTER_ROWS:
        expression = _filter_expression(
            transform.where,
            generate_where_clause,
            remove=transform.operation == "remove_rows",
        )
        return f"{df_name}.filter({expression})" if expression else df_name

    elif transform.type == TransformType.AGGREGATE:
        agg_dict = []
        for agg_func in transform.aggregations:
            for column_id in transform.column_ids:
                name = f"{column_id}_{agg_func}"
                agg_dict.append(
                    f"{_as_literal(name)} : {df_name}[{_as_literal(column_id)}].{agg_func}()"
                )
        return f"{df_name}.agg(**{{{','.join(agg_dict)}}})"

    elif transform.type == TransformType.GROUP_BY:
        column_ids, aggregation = transform.column_ids, transform.aggregation
        columns = transform.aggregation_column_ids or all_columns
        aggregation_columns = [col for col in columns if col not in column_ids]
        aggs: list[str] = []
        for column_id in aggregation_columns:
            agg_alias = f"{column_id}_{aggregation}"
            aggs.append(
                f"{_as_literal(agg_alias)} : {df_name}[{_as_literal(column_id)}].{aggregation}()"
            )
        if transform.drop_na:
            df_name = f"{df_name}.drop_null({_list_of_strings(column_ids)})"
        return f"{df_name}.group_by({_list_of_strings(column_ids)}).aggregate(**{{{','.join(aggs)}}})"

    elif transform.type == TransformType.SELECT_COLUMNS:
        column_ids = transform.column_ids
        return f"{df_name}.select({_list_of_strings(column_ids)})"

    elif transform.type == TransformType.SAMPLE_ROWS:
        n, seed = transform.n, transform.seed
        return f"{df_name}.sample({n} / {df_name}.count().execute(), method='row', seed={seed})"

    elif transform.type == TransformType.SHUFFLE_ROWS:
        return f"{df_name}.order_by(ibis.random())"

    elif transform.type == TransformType.EXPLODE_COLUMNS:
        column_ids = transform.column_ids
        return f"{df_name}.unnest({_list_of_strings(column_ids)})"

    elif transform.type == TransformType.EXPAND_DICT:
        column_id = repr(transform.column_id)
        check = _check_expanded_columns_code(
            df_name, column_id, f"{df_name}[{column_id}].type().names"
        )
        return f"{df_name}\n{check}\n{df_name} = {df_name}.unpack({column_id})"

    elif transform.type == TransformType.UNIQUE:
        column_ids = transform.column_ids
        return f"{df_name}.distinct(on={_list_of_strings(column_ids)}, keep={_as_literal(transform.keep)})"

    elif transform.type == TransformType.PIVOT:
        if not transform.index_column_ids:
            index_column_ids = _list_of_strings(
                list(
                    filter(
                        lambda col: (
                            col not in transform.column_ids
                            and col not in transform.value_column_ids
                        ),
                        all_columns,
                    )
                )
            )
        else:
            index_column_ids = _list_of_strings(transform.index_column_ids)

        if not transform.value_column_ids:
            value_column_ids = _list_of_strings(
                list(
                    filter(
                        lambda col: (
                            col not in transform.column_ids
                            and col not in transform.index_column_ids
                        ),
                        all_columns,
                    )
                )
            )
        else:
            value_column_ids = _list_of_strings(transform.value_column_ids)

        column_ids = transform.column_ids
        agg_func = transform.aggregation

        pivot_code = (
            f"{df_name}.pivot_wider("
            f"names_from={_list_of_strings(column_ids)}, "
            f"id_cols={index_column_ids}, "
            f"values_from={_list_of_strings(value_column_ids)}, "
            f"names_prefix={_as_literal(value_column_ids[0]) if len(value_column_ids) == 1 else _as_literal('')}, "
            f"values_agg={_as_literal(agg_func)})"
        )

        rename_code = f'{df_name} = {df_name}.rename(**{{f"{{col}}_{agg_func}": col for col in {df_name}.columns if col not in {index_column_ids}}})'
        return f"{pivot_code}\n{rename_code}"

    assert_never(transform.type)


def _as_literal(value: Any) -> str:
    if isinstance(value, str):
        # escape backslashes
        value = value.replace("\\", "\\\\")
        # convert newlines to spaces
        value = value.replace("\n", " ")
        # convert \r to spaces
        value = value.replace("\r", " ")
        # escape double quotes
        value = value.replace('"', '\\"')
        # remove null bytes
        value = value.replace("\x00", "")
        return f'"{value}"'
    if value == "inf":
        return "float('inf')"
    if value == "-inf":
        return "float('-inf')"
    return f"{value}"


def _list_of_strings(value: list[Any] | Any) -> str:
    if isinstance(value, list):
        return f"[{', '.join(_as_literal(v) for v in value)}]"
    return _as_literal(value)


def _args_list(*args: str) -> str:
    return ", ".join(arg for arg in args if arg)
