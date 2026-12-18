# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import datetime
from typing import TYPE_CHECKING, Any, assert_never

from marimo._plugins.ui._impl.dataframes.transforms.types import (
    FilterCondition,
    FilterGroup,
    RangeValue,
    Transform,
    TransformType,
    temporal_filter_type,
)
from marimo._plugins.ui._impl.tables.table_manager import regex_literal

POLARS_EXPLICIT_EXPLODE_MIN_VERSION = "1.36.0"

# Filters whose widget semantics depend on nulls, so the printers build the
# negated form themselves instead of wrapping the positive one in `~`.
_NULL_AWARE_OPERATORS = frozenset({"in", "not_in", "is_empty"})

# Operators where a pandas null survives `~(...)` because a comparison against
# NaN is False, while the widget drops the null row. The negated form has to
# exclude the nulls explicitly.
_NEGATED_EXCLUDES_NULLS = frozenset(
    {
        ">",
        "<",
        ">=",
        "<=",
        "between",
        "is_true",
        "is_false",
        "contains",
        "regex",
        "starts_with",
        "ends_with",
    }
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from narwhals import Schema

    from marimo._plugins.ui._impl.dataframes.transforms.types import (
        Operator,
        RangeBound,
    )


def python_print_transforms(
    df_name: str,
    all_columns: list[str],
    transforms: list[Transform],
    print_transform: Callable[[str, list[str], Transform], str],
) -> str:
    df_next_name = f"{df_name}_next"
    strs: list[str] = []
    for transform in transforms:
        strs.append(
            f"{df_next_name} = {print_transform(df_next_name, all_columns, transform)}"
        )
    return "\n".join([f"{df_next_name} = {df_name}"] + strs)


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


def python_print_pandas(
    df_name: str,
    all_columns: list[str],
    transform: Transform,
    *,
    nullable_columns: frozenset[str] = frozenset(),
) -> str:
    def generate_where_clause(
        df_name: str, where: FilterCondition, operation: str = "keep_rows"
    ) -> str:
        column_id, operator, value = (
            where.column_id,
            where.operator,
            where.value,
        )
        col = f"{df_name}[{_as_literal(column_id)}]"

        result: str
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
        elif operator == "in" or operator == "not_in":
            result = _in_clause(
                operator,
                where.negate,
                value,
                lambda values: f"{col}.isin({_list_of_strings(values)})",
                f"{col}.isna()",
                f"{col}.notna()",
            )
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
            result = _is_empty_clause(
                where.negate,
                f"({col} == '')",
                f"({col} != '')",
                f"{col}.isna()",
                f"{col}.notna()",
            )
        else:
            raise ValueError(f"Unknown operator: {operator}")

        if where.negate and operator not in _NULL_AWARE_OPERATORS:
            result = f"~({result})"
            # A nullable dtype yields `NA` for the null rows, and the `~(...)`
            # that removes the matching rows drops them; on a plain dtype the
            # comparison is `False`, so the nulls have to be excluded by hand.
            if operator in _NEGATED_EXCLUDES_NULLS and not (
                operation == "remove_rows"
                and column_id in nullable_columns
                and operator in {"is_true", "is_false"}
            ):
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
        operation, group = transform.operation, transform.where
        if not group.children:
            return df_name
        where_clauses = [
            generate_where_clause(df_name, condition, operation)
            for condition in group.children
            if isinstance(
                condition, FilterCondition
            )  # TODO: handle nested FilterGroup (OR, negate)
        ]
        if operation == "keep_rows" and len(where_clauses) == 1:
            return f"{df_name}[{where_clauses[0]}]"
        expression = " & ".join(f"({clause})" for clause in where_clauses)
        return (
            f"{df_name}[{expression}]"
            if operation == "keep_rows"
            else f"{df_name}[~({expression})]"
        )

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
            return f"{df_name}[{_list_of_strings(column_ids)}].drop_duplicates().reset_index(drop=True)"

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
        column_id = _as_literal(transform.column_id)
        return (
            f"{df_name}\n"
            f"_dict_index = {df_name}.columns.get_loc({column_id})\n"
            f"_expanded = pd.json_normalize({df_name}.pop({column_id}).map(lambda value: {{}} if value is None or (isinstance(value, float) and value != value) else value), max_level=0).set_axis({df_name}.index, axis=0)\n"
            f"{df_name} = pd.concat([{df_name}.iloc[:, :_dict_index], _expanded, {df_name}.iloc[:, _dict_index:]], axis=1)"
        )

    elif transform.type == TransformType.UNIQUE:
        column_ids = transform.column_ids
        return f"{df_name}.drop_duplicates({_list_of_strings(column_ids)}, keep={_as_literal(transform.keep)})"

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
        column_ids = transform.column_ids
        agg_func = transform.aggregation

        args = _args_list(
            f"index={index_columns}",
            f"columns={_list_of_strings(column_ids)}",
            f"values={value_columns}",
            f"aggfunc={_as_literal(agg_func)}",
            "sort=False",
        )
        pivot_code = f"{df_name}.pivot_table({args}).sort_index(axis=0)"
        # Fill NaN with 0 for count/sum aggregations to match narwhals behavior
        fill_code = (
            f"{df_name} = {df_name}.fillna(0)"
            if agg_func in ("count", "sum")
            else ""
        )
        flatten_columns_code = (
            f"{df_name}.columns = ["
            f"f\"{{'_'.join(map(str, col)).strip()}}_{agg_func}\" "
            f'if isinstance(col, tuple) else f"{{col}}_{agg_func}" '
            f"for col in {df_name}.columns]"
        )
        reset_index_code = f"{df_name} = {df_name}.reset_index()"
        code_parts = [
            pivot_code,
            fill_code,
            flatten_columns_code,
            reset_index_code,
        ]
        return "\n".join(part for part in code_parts if part)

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
        elif operator == "in" or operator == "not_in":
            result = _in_clause(
                operator,
                where.negate,
                value,
                lambda values: f"{col}.is_in({_list_of_strings(values)})",
                f"{col}.is_null()",
                f"{col}.is_not_null()",
            )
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
            result = _is_empty_clause(
                where.negate,
                f'({col} == "")',
                f'({col} != "")',
                f"{col}.is_null()",
                f"{col}.is_not_null()",
            )
        else:
            raise ValueError(f"Unknown operator: {operator}")

        if where.negate and operator not in _NULL_AWARE_OPERATORS:
            result = f"~({result})"
            if operator in {"contains", "regex", "starts_with", "ends_with"}:
                result = f"({result} & {col}.is_not_null())"

        return result

    if transform.type == TransformType.COLUMN_CONVERSION:
        column_id, data_type = transform.column_id, transform.data_type
        temporal_parsers = {
            "date": ("Date", "to_date"),
            "datetime64": ("Datetime", "to_datetime"),
        }
        temporal_parser = temporal_parsers.get(
            data_type.replace("_", "").lower()
        )
        if temporal_parser is not None:
            dtype, parser = temporal_parser
            column = repr(column_id)
            selector = repr(f"^{regex_literal(column_id)}$")
            strict = transform.errors == "raise"
            return "\n".join(
                [
                    df_name,
                    f"if {df_name}.collect_schema()[{column}] == pl.String:",
                    f"    {df_name} = {df_name}.with_columns(pl.col({selector}).str.{parser}(strict={strict}))",
                    "else:",
                    f"    {df_name} = {df_name}.cast({{{column}: pl.{dtype}}}, strict={strict})",
                ]
            )
        try:
            import polars.datatypes as pl_datatypes

            data_type = str(pl_datatypes.numpy_char_code_to_dtype(data_type))
        except Exception:
            pass
        return f"{df_name}.cast({{{_as_literal(column_id)}: pl.{data_type}}}, strict={transform.errors == 'raise'})"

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
        operation, group = transform.operation, transform.where
        if not group.children:
            return df_name
        where_clauses = [
            generate_where_clause_polars(condition)
            for condition in group.children
            if isinstance(
                condition, FilterCondition
            )  # TODO: handle nested FilterGroup (OR, negate)
        ]
        if operation == "keep_rows" and len(where_clauses) == 1:
            return f"{df_name}.filter({where_clauses[0]})"
        expression = " & ".join(f"({clause})" for clause in where_clauses)
        return (
            f"{df_name}.filter({expression})"
            if operation == "keep_rows"
            else f"{df_name}.filter(~({expression}))"
        )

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
        column_id = _as_literal(transform.column_id)
        return f"{df_name}.unnest({column_id})"

    elif transform.type == TransformType.UNIQUE:
        column_ids = transform.column_ids
        return f"{df_name}.unique(subset={_list_of_strings(column_ids)}, keep={_as_literal(transform.keep)})"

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

        args = _args_list(
            f"on={_list_of_strings(transform.column_ids)}",
            f"index={index_column_ids}",
            f"values={value_column_ids}",
            f"aggregate_function={_as_literal(transform.aggregation) if transform.aggregation != 'count' else _as_literal('len')}",
        )
        pivot_code = f"{df_name}.pivot({args}).sort(by={index_column_ids})"
        # Fill NaN with 0 for count/sum aggregations AFTER pivot to match narwhals behavior
        # Only fill numeric columns (not index columns which retain original types)
        fill_null_code = (
            f"{df_name} = {df_name}.with_columns(pl.selectors.numeric().fill_null(0))"
            if transform.aggregation in ["count", "sum"]
            else ""
        )
        lambda_code = (
            f'lambda col,replacements=replacements: {_as_literal(transform.value_column_ids[0])} + f"_{{col.translate(replacements)}}_{transform.aggregation}"'
            if len(transform.value_column_ids) == 1
            else f"lambda col, replacements=replacements: f'{{col.translate(replacements)}}_{transform.aggregation}'"
        ) + f" if col not in {index_column_ids} else col"
        rename_code = (
            'replacements = str.maketrans({"{": "", "}": "", \'"\': "", ",": "_"})\n'
            f"{df_name} = {df_name}.rename({lambda_code})"
        )
        code_parts = [pivot_code, fill_null_code, rename_code]
        return "\n".join(part for part in code_parts if part)

    assert_never(transform.type)


def python_print_narwhals(
    df_name: str,
    transforms: list[Transform],
    filter_schemas: dict[int, Schema],
) -> str | None:
    """Print comparisons and projections for PyArrow tables and DuckDB relations."""
    imports: set[str] = set()
    nw_alias = "_narwhals" if df_name == "_nw" else "_nw"
    dt_alias = "_datetime" if df_name == "_dt" else "_dt"

    def predicate(
        node: FilterGroup | FilterCondition, schema: Schema
    ) -> str | None:
        if isinstance(node, FilterGroup):
            parts = []
            for child in node.children:
                part = predicate(child, schema)
                if part is None:
                    return None
                if part:
                    parts.append(part)
            separator = " & " if node.operator == "and" else " | "
            expr = separator.join(parts)
            if len(parts) > 1:
                expr = f"({expr})"
            return f"~{expr}" if node.negate and expr else expr

        op = _comparison_operator(node.comparison_operator)
        if op is None:
            return None
        column = f"{nw_alias}.col({node.column_id!r})"
        value = repr(node.value)
        dtype = schema.get(node.column_id)
        temporal = temporal_filter_type(dtype)
        if temporal and node.value is not None:
            imports.add(f"import datetime as {dt_alias}")
            value = f"{dt_alias}.{temporal.__name__}.fromisoformat({str(node.value)!r})"
        elif dtype is not None and dtype.is_decimal():
            column += f".cast({nw_alias}.Float64)"
            if node.value is not None:
                value = f"float({str(node.value)!r})"
        return f"({column} {op} {value})"

    name = f"{df_name}_next"
    lines = [f"{name} = {df_name}"]
    for index, transform in enumerate(transforms):
        if transform.type == TransformType.FILTER_ROWS:
            schema = filter_schemas.get(index)
            if schema is None:
                return None
            expr = predicate(transform.where, schema)
            if expr == "":
                continue
            if expr is None:
                return None
            if transform.operation == "remove_rows":
                expr = f"~{expr}"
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
    def generate_where_clause(df_name: str, where: FilterCondition) -> str:
        column_id, operator, value = (
            where.column_id,
            where.operator,
            where.value,
        )
        col = f"{df_name}[{_as_literal(column_id)}]"

        result: str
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
        elif operator == "in" or operator == "not_in":
            result = _in_clause(
                operator,
                where.negate,
                value,
                lambda values: f"({col}.isin({_list_of_strings(values)}))",
                f"({col}.isnull())",
                f"({col}.notnull())",
            )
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
            result = _is_empty_clause(
                where.negate,
                f'({col} == "")',
                f'({col} != "")',
                f"({col}.isnull())",
                f"({col}.notnull())",
            )
        else:
            raise ValueError(f"Unknown operator: {operator}")

        if where.negate and operator not in _NULL_AWARE_OPERATORS:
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
        group, operation = transform.where, transform.operation
        expressions = [
            generate_where_clause(df_name, condition)
            for condition in group.children
            if isinstance(
                condition, FilterCondition
            )  # TODO: handle nested FilterGroup (OR, negate)
        ]
        expression = " & ".join(expressions)
        return (
            f"{df_name}.filter({expression})"
            if operation == "keep_rows"
            else f"{df_name}.filter(~({expression}))"
        )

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
        column_id = transform.column_id
        return f"{df_name}.unpack({_as_literal(column_id)})"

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


def _in_clause(
    operator: str,
    negate: bool,
    value: Any,
    membership: Callable[[list[Any]], str],
    is_null: str,
    not_null: str,
) -> str:
    """Match the widget's null handling for the `in` and `not_in` filters.

    The widget keeps null rows for `not in [...]`, and matches them for
    `in [..., null]`, so a bare membership test does not line up with it.
    """
    values = list(value) if isinstance(value, list | tuple) else []
    has_null = None in values
    members = membership([item for item in values if item is not None])
    keep = (operator == "in") != negate
    if keep:
        return f"({members} | {is_null})" if has_null else members
    if has_null:
        return f"(~{members} & {not_null})"
    return f"(~{members} | {is_null})"


def _is_empty_clause(
    negate: bool,
    empty: str,
    not_empty: str,
    is_null: str,
    not_null: str,
) -> str:
    """Match the widget's null handling for the `is empty` filter.

    The widget does not treat a null as empty, so the negated form has to keep
    the null rows instead of relying on `~(...)`.
    """
    if negate:
        return f"(({not_empty}) | {is_null})"
    return f"(({empty}) & {not_null})"
