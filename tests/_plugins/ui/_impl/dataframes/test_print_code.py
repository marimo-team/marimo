from __future__ import annotations

import ast
import datetime
import string
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, cast
from unittest.mock import patch

import narwhals.stable.v2 as nw
import pytest
from hypothesis import assume, example, given, settings, strategies as st

from marimo._dependencies.dependencies import DependencyManager
from marimo._plugins import ui
from marimo._plugins.ui._impl.dataframes.transforms.apply import (
    _apply_transforms,
)
from marimo._plugins.ui._impl.dataframes.transforms.handlers import (
    NarwhalsTransformHandler,
)
from marimo._plugins.ui._impl.dataframes.transforms.print_code import (
    python_print_ibis,
    python_print_pandas,
    python_print_polars,
    python_print_transforms,
)
from marimo._plugins.ui._impl.dataframes.transforms.types import (
    AggregateTransform,
    ColumnConversionTransform,
    DataFrameType,
    ExpandDictTransform,
    ExplodeColumnsTransform,
    FilterCondition,
    FilterGroup,
    FilterRowsTransform,
    GroupByTransform,
    Operator,
    PivotTransform,
    RenameColumnTransform,
    SampleRowsTransform,
    SelectColumnsTransform,
    ShuffleRowsTransform,
    SortColumnTransform,
    Transform,
    Transformations,
    TransformType,
    UniqueKeep,
    UniqueTransform,
)
from marimo._runtime.functions import EmptyArgs
from marimo._utils.narwhals_utils import make_lazy
from tests._data.mocks import create_dataframes

if TYPE_CHECKING:
    import pandas as pd
    import polars as pl

any_column_id = st.one_of(
    st.text(
        min_size=1,
        alphabet=string.ascii_letters + string.digits + "_",
    ),
)

defined_column_id = st.sampled_from(
    [
        "strings",
        "integers",
        "floats",
        "booleans",
        "dates",
        "times",
        "datetimes",
        "mixed",
        "dicts",
        "lists",
    ]
)


def create_transform_strategy(
    column_id: st.SearchStrategy[str],
    string_column_id: st.SearchStrategy[str | int] | None = None,
    bool_column_id: st.SearchStrategy[str | int] | None = None,
    comparison_column_id: st.SearchStrategy[str | int] | None = None,
    list_column_id: st.SearchStrategy[str | int] | None = None,
    df_size: int = 3,
) -> st.SearchStrategy[Transform]:
    column_ids = st.lists(column_id, min_size=1, unique=True)
    aggregation_column_ids = st.one_of(
        st.just([]),
        st.lists(column_id, min_size=1, unique=True),
    )
    index_column_ids = st.one_of(
        st.just([]),
        st.lists(column_id, min_size=1, unique=True),
    )

    if string_column_id is None:
        string_column_id = column_id
    if bool_column_id is None:
        bool_column_id = column_id
    if comparison_column_id is None:
        comparison_column_id = column_id
    if list_column_id is None:
        list_column_id = column_id

    numpy_data_type = st.sampled_from(["str", "bool"])
    aggregation = st.sampled_from(
        ["count", "sum", "mean", "median", "min", "max"]
    )

    # Strategies for each condition type
    comparison_condition_strategy = st.builds(
        FilterCondition,
        type=st.just("condition"),
        column_id=comparison_column_id,
        operator=st.sampled_from(["==", "!=", "<", ">", "<=", ">="]),
        value=st.one_of(
            st.integers(), st.floats(allow_infinity=False, allow_nan=False)
        ),
    )

    boolean_condition_strategy = st.builds(
        FilterCondition,
        type=st.just("condition"),
        column_id=bool_column_id,
        operator=st.sampled_from(["is_true", "is_false"]),
        value=st.just(None),
    )

    string_condition_strategy = st.builds(
        FilterCondition,
        type=st.just("condition"),
        column_id=string_column_id,
        operator=st.sampled_from(
            [
                "equals",
                "does_not_equal",
                "contains",
                "regex",
                "starts_with",
                "ends_with",
            ]
        ),
        value=st.text(alphabet=string.ascii_letters + string.digits),
    )

    list_condition_strategy = st.builds(
        FilterCondition,
        type=st.just("condition"),
        column_id=list_column_id,
        operator=st.sampled_from(["in", "not_in"]),
        value=st.lists(st.one_of(st.text()), min_size=1),
    )

    condition_strategy = st.one_of(
        comparison_condition_strategy,
        boolean_condition_strategy,
        string_condition_strategy,
        list_condition_strategy,
    )

    column_conversion_transform_strategy = st.builds(
        ColumnConversionTransform,
        type=st.just(TransformType.COLUMN_CONVERSION),
        column_id=column_id,
        data_type=numpy_data_type,
        errors=st.sampled_from(["ignore", "raise"]),
    )

    rename_column_transform_strategy = st.builds(
        RenameColumnTransform,
        type=st.just(TransformType.RENAME_COLUMN),
        column_id=column_id,
        new_column_id=column_id,
    ).filter(lambda x: x.column_id != x.new_column_id)

    sort_column_transform_strategy = st.builds(
        SortColumnTransform,
        type=st.just(TransformType.SORT_COLUMN),
        column_id=column_id,
        ascending=st.booleans(),
        na_position=st.sampled_from(["first", "last"]),
    )

    filter_group_strategy = st.builds(
        FilterGroup,
        type=st.just("group"),
        operator=st.just("and"),
        children=st.lists(condition_strategy, min_size=1),
    )

    filter_rows_transform_strategy = st.builds(
        FilterRowsTransform,
        type=st.just(TransformType.FILTER_ROWS),
        operation=st.sampled_from(["keep_rows", "remove_rows"]),
        where=filter_group_strategy,
    )

    group_by_transform_strategy = st.builds(
        GroupByTransform,
        type=st.just(TransformType.GROUP_BY),
        column_ids=column_ids,
        drop_na=st.booleans(),
        aggregation=aggregation,
        aggregation_column_ids=aggregation_column_ids,
    )

    aggregate_transform_strategy = st.builds(
        AggregateTransform,
        type=st.just(TransformType.AGGREGATE),
        column_ids=column_ids,
        aggregations=st.lists(aggregation, min_size=1),
    )

    select_columns_transform_strategy = st.builds(
        SelectColumnsTransform,
        type=st.just(TransformType.SELECT_COLUMNS),
        column_ids=column_ids,
    )

    shuffle_rows_transform_strategy = st.builds(
        ShuffleRowsTransform,
        type=st.just(TransformType.SHUFFLE_ROWS),
        seed=st.integers(),
    )

    sample_rows_transform_strategy = st.builds(
        SampleRowsTransform,
        type=st.just(TransformType.SAMPLE_ROWS),
        n=st.integers(min_value=1, max_value=df_size),
        replace=st.booleans(),
        seed=st.integers(),
    )

    explode_columns_transform_strategy = st.builds(
        ExplodeColumnsTransform,
        type=st.just(TransformType.EXPLODE_COLUMNS),
        column_ids=column_ids,
    )

    expand_dict_transform_strategy = st.builds(
        ExpandDictTransform,
        type=st.just(TransformType.EXPAND_DICT),
        column_id=column_id,
    )

    pivot_transform_strategy = st.builds(
        PivotTransform,
        type=st.just(TransformType.PIVOT),
        column_ids=column_ids,
        index_column_ids=index_column_ids,
        aggregation=aggregation,
        value_column_ids=aggregation_column_ids,
    )

    # Combine all transform strategies
    transform_strategy = st.one_of(
        column_conversion_transform_strategy,
        rename_column_transform_strategy,
        sort_column_transform_strategy,
        filter_rows_transform_strategy,
        group_by_transform_strategy,
        aggregate_transform_strategy,
        select_columns_transform_strategy,
        shuffle_rows_transform_strategy,
        sample_rows_transform_strategy,
        explode_columns_transform_strategy,
        expand_dict_transform_strategy,
        pivot_transform_strategy,
    )

    return transform_strategy


transformations_strategy = st.builds(
    Transformations,
    transforms=st.lists(create_transform_strategy(any_column_id), min_size=1),
)


@pytest.mark.parametrize("backend", ["pyarrow", "duckdb"])
@pytest.mark.parametrize("operator", [">=", "=="])
@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("string", "b"),
        ("date", "2026-01-02"),
        ("date", datetime.date(2026, 1, 2)),
        ("timestamp", "2026-01-02T12:00:00"),
        ("timestamp", datetime.datetime(2026, 1, 2, 12)),
        ("time", "12:00:00"),
        ("time", datetime.time(12)),
        ("decimal", "1.99"),
    ],
)
def test_copy_code_filter_comparisons(
    backend: str,
    operator: Operator,
    column: str,
    value: str | datetime.date | datetime.time,
) -> None:
    pa = pytest.importorskip("pyarrow")
    table = pa.table(
        {
            "string": ["a", "b", "c"],
            "date": [datetime.date(2026, 1, i) for i in (1, 2, 3)],
            "timestamp": [
                datetime.datetime(2026, 1, i, 12) for i in (1, 2, 3)
            ],
            "time": [datetime.time(i) for i in (11, 12, 13)],
            "decimal": [Decimal(v) for v in ("1.10", "1.99", "2.50")],
        }
    )
    df = (
        pytest.importorskip("duckdb").from_arrow(table)
        if backend == "duckdb"
        else table
    )
    _assert_filter_matches_runtime(
        {"df": df}, FilterCondition(column, operator, value=value)
    )


@pytest.mark.parametrize("df_name", ["_dt", "_nw"])
def test_copy_code_preserves_input_name(df_name: str) -> None:
    pa = pytest.importorskip("pyarrow")
    table = pa.table({"day": [datetime.date(2026, 1, i) for i in (1, 2)]})
    _assert_filter_matches_runtime(
        {df_name: table},
        FilterCondition("day", "==", value="2026-01-02"),
        df_name=df_name,
    )


def test_copy_code_negated_comparison_with_nan() -> None:
    pa = pytest.importorskip("pyarrow")
    table = pa.table({"x": [float("nan"), 0.0, 2.0]})
    _assert_filter_matches_runtime(
        {"df": table}, FilterCondition("x", ">", value=1, negate=True)
    )


@pytest.mark.parametrize("backend", ["pandas", "polars", "ibis"])
@pytest.mark.parametrize("drop_na", [True, False])
def test_group_by_drop_na(backend: str, drop_na: bool) -> None:
    module = pytest.importorskip(backend)
    data = {"a": ["x", None, "y"], "b": ["a", "b", None], "c": [None, 2, 3]}
    df = module.memtable(data) if backend == "ibis" else module.DataFrame(data)
    transform = GroupByTransform(
        type=TransformType.GROUP_BY,
        column_ids=["a", "b"],
        drop_na=drop_na,
        aggregation="count",
        aggregation_column_ids=["c"],
    )
    code = NarwhalsTransformHandler.as_python_code(
        nw.from_native(df).lazy(), "df", list(data), [transform]
    )
    assert code is not None
    namespace = {"df": df, "pl": module}
    exec(code, namespace)
    result = nw.from_native(namespace["df_next"]).lazy().collect()
    assert sorted(result["c_count"].to_list()) == (
        [0] if drop_na else [0, 1, 1]
    )


def test_pandas_group_by_only_keys_drop_na() -> None:
    pd = pytest.importorskip("pandas")
    df = pd.DataFrame({"a": ["x", None, "y", "x"], "b": ["a", "b", None, "a"]})
    transform = GroupByTransform(
        type=TransformType.GROUP_BY,
        column_ids=["a", "b"],
        drop_na=True,
        aggregation="sum",
        aggregation_column_ids=[],
    )
    result = NarwhalsTransformHandler.handle_group_by(
        nw.from_native(df).lazy(), transform
    ).collect()
    code = python_print_pandas("df", list(df.columns), transform)
    copied = eval(code, {"df": df})
    assert result.rows() == nw.from_native(copied).rows() == [("x", "a")]


@pytest.mark.parametrize(
    ("keep", "expected"), [("first", [1, 2, 3]), ("last", [3, 4, 5])]
)
def test_polars_unique_order(keep: UniqueKeep, expected: list[int]) -> None:
    pl = pytest.importorskip("polars")
    df = pl.DataFrame({"a": ["b", "a", "c", "a", "b"], "b": [1, 2, 3, 4, 5]})
    transform = UniqueTransform(
        type=TransformType.UNIQUE, column_ids=["a"], keep=keep
    )
    code = python_print_polars("df", df.columns, transform)
    assert "maintain_order=True" in code
    assert eval(code, {"df": df})["b"].to_list() == expected


@pytest.mark.parametrize(
    ("keep", "expected"),
    [
        ("first", [1, 2, 3]),
        ("last", [3, 4, 5]),
        ("none", [3]),
        ("any", [1, 2, 3]),
    ],
)
def test_pandas_unique_keep(keep: UniqueKeep, expected: list[int]) -> None:
    pd = pytest.importorskip("pandas")
    df = pd.DataFrame({"a": ["b", "a", "c", "a", "b"], "b": [1, 2, 3, 4, 5]})
    transform = UniqueTransform(
        type=TransformType.UNIQUE, column_ids=["a"], keep=keep
    )
    code = python_print_pandas("df", list(df.columns), transform)
    assert eval(code, {"df": df})["b"].to_list() == expected


def _assert_filter_matches_runtime(
    namespace: dict[str, Any],
    condition: FilterCondition,
    operation: Literal["keep_rows", "remove_rows"] = "keep_rows",
    *,
    df_name: str = "df",
) -> None:
    df = namespace[df_name]
    transform = FilterRowsTransform(
        type=TransformType.FILTER_ROWS,
        operation=operation,
        where=FilterGroup(children=(condition,)),
    )
    handler = NarwhalsTransformHandler()
    frame = nw.from_native(df).lazy()
    expected, _ = handler.handle_filter_rows(frame, transform)
    code = handler.as_python_code(
        frame, df_name, frame.collect_schema().names(), [transform]
    )
    assert code is not None
    exec(code, namespace)
    assert namespace[df_name] is df
    result = namespace[f"{df_name}_next"]
    assert isinstance(result, type(df))
    actual = nw.from_native(result).lazy().collect()
    assert actual.to_dict(as_series=False) == expected.collect().to_dict(
        as_series=False
    )


def _filter_step(
    column: str, operator: Operator, value: str | dict[str, str]
) -> dict[str, object]:
    condition = {
        "type": "condition",
        "column_id": column,
        "operator": operator,
        "value": value,
    }
    return {
        "type": "filter_rows",
        "operation": "keep_rows",
        "where": {"type": "group", "children": [condition]},
    }


@pytest.mark.parametrize("backend", ["pandas", "polars", "polars-lazy"])
@pytest.mark.parametrize(
    "values",
    [
        [datetime.date(2024, 1, i) for i in (1, 2, 3)],
        [datetime.datetime(2024, 1, i, 12, 30, 0, 123456) for i in (1, 2, 3)],
        [
            datetime.datetime(2024, 1, i, tzinfo=datetime.UTC)
            for i in (1, 2, 3)
        ],
        [datetime.time(i, 30, 0, 123456) for i in (1, 2, 3)],
    ],
    ids=["date", "datetime", "utc", "time"],
)
@pytest.mark.parametrize("column", ["temporal", "strings"])
@pytest.mark.parametrize("operator", [">=", "==", "between"])
def test_temporal_filter_matches_runtime(
    backend: str,
    values: list[datetime.date | datetime.time],
    column: str,
    operator: Operator,
) -> None:
    strings = [v.isoformat() for v in values]
    value = (
        {"min": strings[0], "max": strings[1]}
        if operator == "between"
        else strings[1]
    )
    data = {
        "temporal": [None, *values],
        "strings": [None, *strings],
    }
    if backend == "pandas":
        pd = pytest.importorskip("pandas")
        df = pd.DataFrame(data, dtype=object)
        namespace = {"pd": pd, "df": df}
    else:
        pl = pytest.importorskip("polars")
        df = pl.DataFrame(data)
        if backend == "polars-lazy":
            df = df.lazy()
        namespace = {"pl": pl, "df": df}
    widget = ui.dataframe(df)
    widget._update({"transforms": [_filter_step(column, operator, value)]})
    code = widget._get_dataframe(EmptyArgs()).python_code
    assert code is not None
    assert "infer_dtype" not in code
    assert "collect_schema" not in code
    exec(code, namespace)
    expected = nw.from_native(widget.value).lazy().collect()
    actual = nw.from_native(namespace["df_next"]).lazy().collect()
    assert actual.to_dict(as_series=False) == expected.to_dict(as_series=False)


def test_temporal_filter_history_matches_runtime() -> None:
    pd = pytest.importorskip("pandas")
    df = pd.DataFrame({"d": [datetime.date(2024, 1, 1)], "s": ["2024-01-02"]})
    widget = ui.dataframe(df)
    step = _filter_step("d", ">=", "2024-01-02")
    rename = {
        "type": "rename_column",
        "column_id": "d",
        "new_column_id": "day",
    }

    widget._update({"transforms": [step]})
    assert widget._get_dataframe(EmptyArgs()).total_rows == 0
    with patch.object(
        NarwhalsTransformHandler,
        "handle_filter_rows",
        wraps=NarwhalsTransformHandler.handle_filter_rows,
    ) as apply_filter:
        widget._update({"transforms": [step, rename]})
        apply_filter.assert_not_called()

    code = widget._get_dataframe(EmptyArgs()).python_code
    assert code is not None
    namespace = {"df": df, "pd": pd}
    exec(code, namespace)
    pd.testing.assert_frame_equal(namespace["df_next"], widget.value)

    text_step = _filter_step("s", ">=", "2024-01-02")
    widget._update({"transforms": [text_step]})
    code = widget._get_dataframe(EmptyArgs()).python_code
    assert code is not None
    exec(code, namespace)
    pd.testing.assert_frame_equal(namespace["df_next"], df)


_STRING_FILTER_BACKENDS = ["pandas-object", "pandas-string", "polars", "ibis"]


def _assert_string_filter_matches_runtime(
    backend: str,
    strings: list[str | None],
    operator: Operator,
    value: str | tuple[str | None, ...] | None,
    negate: bool,
    operation: Literal["keep_rows", "remove_rows"],
) -> None:
    data = {"strings": strings, "row_id": list(range(len(strings)))}
    if backend.startswith("pandas"):
        pd = pytest.importorskip("pandas")
        df = pd.DataFrame(data).astype(
            {"strings": "object" if backend == "pandas-object" else "string"}
        )
        namespace = {"pd": pd, "df": df}
    elif backend == "polars":
        pl = pytest.importorskip("polars")
        df = pl.DataFrame(data, schema_overrides={"strings": pl.String})
        namespace = {"pl": pl, "df": df}
    else:
        ibis = pytest.importorskip("ibis")
        pytest.importorskip("duckdb")
        df = ibis.memtable(
            data, schema={"strings": "string", "row_id": "int64"}
        )
        namespace = {"ibis": ibis, "df": df}

    _assert_filter_matches_runtime(
        namespace,
        FilterCondition("strings", operator, value=value, negate=negate),
        operation,
    )


@pytest.mark.parametrize("backend", _STRING_FILTER_BACKENDS)
@pytest.mark.parametrize("operator", ["in", "not_in"])
@pytest.mark.parametrize(
    "value",
    [(), (None,), ("apple",), ("apple", None)],
    ids=["empty", "null-only", "non-null", "mixed"],
)
@pytest.mark.parametrize("negate", [False, True])
@pytest.mark.parametrize("operation", ["keep_rows", "remove_rows"])
def test_print_code_membership_with_nulls(
    backend: str,
    operator: Operator,
    value: tuple[str | None, ...],
    negate: bool,
    operation: Literal["keep_rows", "remove_rows"],
) -> None:
    _assert_string_filter_matches_runtime(
        backend,
        ["apple", None, "", "pear"],
        operator,
        value,
        negate,
        operation,
    )


def test_print_code_pandas_membership_with_missing_values() -> None:
    pd = pytest.importorskip("pandas")
    df = pd.DataFrame({"x": [1, None, 2]})
    _assert_filter_matches_runtime(
        {"pd": pd, "df": df}, FilterCondition("x", "not_in", value=(1, None))
    )


@pytest.mark.parametrize("backend", _STRING_FILTER_BACKENDS)
@pytest.mark.parametrize("negate", [False, True])
@pytest.mark.parametrize("operation", ["keep_rows", "remove_rows"])
def test_print_code_is_empty_with_nulls(
    backend: str,
    negate: bool,
    operation: Literal["keep_rows", "remove_rows"],
) -> None:
    _assert_string_filter_matches_runtime(
        backend, [None, "", "apple"], "is_empty", None, negate, operation
    )


@pytest.mark.parametrize("backend", _STRING_FILTER_BACKENDS)
@pytest.mark.parametrize(
    "operator", ["contains", "regex", "starts_with", "ends_with"]
)
@pytest.mark.parametrize("value", ["", "a", "a.c"])
@pytest.mark.parametrize("negate", [False, True])
@pytest.mark.parametrize("operation", ["keep_rows", "remove_rows"])
def test_print_code_string_filters_with_nulls(
    backend: str,
    operator: Operator,
    value: str,
    negate: bool,
    operation: Literal["keep_rows", "remove_rows"],
) -> None:
    _assert_string_filter_matches_runtime(
        backend,
        [None, "", "abc", "a.c", "cba", "zzz"],
        operator,
        value,
        negate,
        operation,
    )


@pytest.mark.parametrize("backend", _STRING_FILTER_BACKENDS)
@given(
    strings=st.lists(
        st.one_of(st.none(), st.text(alphabet="abc .", max_size=10)),
        min_size=1,
        max_size=10,
    ),
    operator=st.sampled_from(
        ["contains", "regex", "starts_with", "ends_with"]
    ),
    value=st.text(alphabet="abc.", max_size=3),
    negate=st.booleans(),
    operation=st.sampled_from(["keep_rows", "remove_rows"]),
)
@settings(deadline=None)
def test_print_code_string_filters_with_generated_nulls(
    backend: str,
    strings: list[str | None],
    operator: Operator,
    value: str,
    negate: bool,
    operation: Literal["keep_rows", "remove_rows"],
) -> None:
    _assert_string_filter_matches_runtime(
        backend, strings, operator, value, negate, operation
    )


def _validate_code(code: str):
    try:
        ast.parse(code)
    except SyntaxError as e:
        raise SyntaxError(f"Invalid Python code for {code}") from e


@given(transform=create_transform_strategy(any_column_id))
@settings(deadline=None)
def test_python_print_pandas(transform: Transform):
    df_name = "df"
    result = python_print_pandas(df_name, ["a"], transform)
    assert isinstance(result, str)
    _validate_code(result)
    assert df_name in result


@given(transform=create_transform_strategy(any_column_id))
@settings(deadline=None)
def test_python_print_polars(transform: Transform):
    df_name = "df"
    result = python_print_polars(df_name, ["a"], transform)
    assert isinstance(result, str)
    _validate_code(result)
    assert df_name in result


@given(transformations=transformations_strategy)
@settings(deadline=None)
@pytest.mark.skip
def test_python_print_ibis(transformations: Transformations):
    df_name = "df"
    result = python_print_transforms(
        df_name, ["a"], transformations.transforms, python_print_ibis
    )
    assert isinstance(result, str)
    _validate_code(result)
    assert df_name in result


QUOTED_COLUMN = "a'b\"{c}"


@pytest.mark.parametrize("index_columns", [["k"], ["k", QUOTED_COLUMN]])
def test_ibis_pivot_index_membership_uses_list(
    index_columns: list[str],
) -> None:
    transform = PivotTransform(
        type=TransformType.PIVOT,
        column_ids=["g"],
        index_column_ids=index_columns,
        value_column_ids=["v"],
        aggregation="sum",
    )
    code = python_print_ibis("df", [*index_columns, "g", "v"], transform)
    (index_list,) = [
        node.comparators[0]
        for node in ast.walk(ast.parse(code))
        if isinstance(node, ast.Compare) and isinstance(node.ops[0], ast.NotIn)
    ]
    assert ast.literal_eval(index_list) == index_columns, code


@pytest.mark.parametrize(
    "printer", [python_print_pandas, python_print_polars, python_print_ibis]
)
@pytest.mark.parametrize(
    "transform",
    [
        AggregateTransform(
            type=TransformType.AGGREGATE,
            column_ids=[QUOTED_COLUMN],
            aggregations=["sum"],
        ),
        GroupByTransform(
            type=TransformType.GROUP_BY,
            column_ids=["g"],
            drop_na=False,
            aggregation="sum",
            aggregation_column_ids=[QUOTED_COLUMN],
        ),
        PivotTransform(
            type=TransformType.PIVOT,
            column_ids=["g"],
            index_column_ids=["i"],
            value_column_ids=[QUOTED_COLUMN],
            aggregation="sum",
        ),
    ],
)
def test_print_code_quoted_column_name_stays_a_string(
    printer, transform: Transform
) -> None:
    code = printer("df", ["g", "i", QUOTED_COLUMN], transform)
    tree = ast.parse(code)
    assert not any(
        isinstance(node, ast.Name) and node.id == "c"
        for node in ast.walk(tree)
    ), code


@given(transformations=transformations_strategy)
@settings(deadline=None)
def test_python_print_transforms(transformations: Transformations):
    df_name = "df"
    # Pandas
    result = python_print_transforms(
        df_name, ["a"], transformations.transforms, python_print_pandas
    )
    assert isinstance(result, str)
    _validate_code(result)
    assert df_name in result
    # Polars
    result = python_print_transforms(
        df_name, ["a"], transformations.transforms, python_print_polars
    )
    assert isinstance(result, str)
    _validate_code(result)
    assert df_name in result
    # Ibis
    # TODO: test ibis python print
    # result = python_print_transforms(
    #     df_name, ["a"], transformations.transforms, python_print_ibis
    # )
    # assert isinstance(result, str)
    # _validate_code(result)
    # assert df_name in result


@given(
    transform=create_transform_strategy(
        defined_column_id,
        string_column_id=st.just("strings"),
        bool_column_id=st.just("booleans"),
        comparison_column_id=st.sampled_from(
            ["integers", "floats", "dates", "times", "datetimes"]
        ),
        list_column_id=st.just("strings"),
        df_size=3,
    )
)
@settings(deadline=None)
@pytest.mark.skipif(
    not DependencyManager.pandas.has(), reason="pandas not installed"
)
def test_print_code_result_matches_actual_transform_pandas(
    transform: Transform,
):
    import pandas as pd

    transformations = Transformations([transform])

    my_df = pd.DataFrame(
        {
            "strings": ["a", "b", "c"],
            "integers": [1, 2, 3],
            "floats": [1.0, 2.0, 3.0],
            "booleans": [True, False, True],
            "dates": [pd.Timestamp("2021-01-01")] * 3,
            "times": [pd.Timestamp("2021-01-01 00:00:00")] * 3,
            "datetimes": [pd.Timestamp("2021-01-01 00:00:00")] * 3,
            "mixed": [1, 2.0, "3"],
            "dicts": [{"a": 1}, {"b": 2}, {"c": 3}],
            "lists": [[1, 2], [3, 4], [5, 6]],
        }
    )

    # Exclude shuffle and sample rows
    assume(
        transform.type
        not in {TransformType.SHUFFLE_ROWS, TransformType.SAMPLE_ROWS}
    )
    # Ignore date, time, datetime columns in filter rows
    if transform.type == TransformType.FILTER_ROWS:
        assume(
            not any(
                condition.column_id in {"dates", "times", "datetimes"}
                for condition in transform.where.children
            )
        )
    # Ignore groupby mean
    if transform.type == TransformType.GROUP_BY:
        assume(transform.aggregation != "mean")
        assume("dict" not in transform.aggregation_column_ids)

    if transform.type == TransformType.PIVOT:
        assume(
            (
                set(transform.column_ids) & set(transform.index_column_ids)
                == set()
            )
            and (
                set(transform.column_ids) & set(transform.value_column_ids)
                == set()
            )
            and (
                set(transform.index_column_ids)
                & set(transform.value_column_ids)
                == set()
            )
        )
        assume(
            not any(
                column_id in {"lists", "dicts", "datetimes"}
                for column_id in transform.column_ids
            )
        )
        assume(
            not any(
                column_id in {"lists", "dicts", "datetimes"}
                for column_id in transform.index_column_ids
            )
        )
        assume(
            not any(
                column_id in {"lists", "dicts", "datetimes"}
                for column_id in transform.value_column_ids
            )
        )

    # Pandas
    pandas_code = python_print_transforms(
        "my_df",
        list(my_df.columns),
        transformations.transforms,
        python_print_pandas,
    )
    assert pandas_code

    try:
        loc = {"pd": pd, "my_df": my_df.copy()}
        exec(pandas_code, {}, loc)
        code_result = loc.get("my_df_next")
    except Exception as code_error:
        code_result = code_error

    try:
        nw_df = nw.from_native(my_df.copy(), eager_only=True).lazy()
        result_nw = _apply_transforms(
            nw_df,
            NarwhalsTransformHandler(),
            transformations,
        )
        real_result = result_nw.collect().to_native()
    except Exception as real_error:
        real_result = real_error

    if isinstance(code_result, Exception) or isinstance(
        real_result, Exception
    ):
        # Allow different error types between pandas and narwhals

        if isinstance(real_result, nw.exceptions.DuplicateError):
            # Pandas doesn't raise DuplicateError, it just creates duplicate columns
            # So if narwhals raised DuplicateError, it's expected that pandas succeeded
            assert not isinstance(code_result, Exception)
            return
        if isinstance(real_result, nw.exceptions.InvalidOperationError):
            # Pandas may allow some operations that narwhals doesn't
            # If narwhals raised InvalidOperationError, pandas might have succeeded
            # or raised a different error - just skip comparison
            return
        if isinstance(real_result, (AttributeError, TypeError)):
            # Narwhals may raise AttributeError for some operations (e.g., duplicate column names in aggregate)
            # Pandas might have succeeded - just skip comparison
            return
        assert type(code_result) is type(real_result)
        assert str(code_result) == str(real_result)
    else:
        # If series, convert to dataframe
        if isinstance(code_result, pd.Series):
            code_result = code_result.to_frame()
        if isinstance(real_result, pd.Series):
            real_result = real_result.to_frame()

        # For pivot transform the column order can be different, enforce column order by sorting.
        if transform.type == TransformType.PIVOT:
            code_result = code_result.loc[:, sorted(code_result.columns)]
            real_result = real_result.loc[:, sorted(real_result.columns)]

        code_result = cast(pd.DataFrame, code_result).reset_index(drop=True)
        real_result = real_result.reset_index(drop=True)

        # For group_by transforms, the row order might differ
        # Sort both dataframes by all columns before comparing
        if transform.type == TransformType.GROUP_BY:
            # Filter out columns with unhashable types (dicts, lists)
            sortable_cols = [
                col
                for col in code_result.columns
                if not any(
                    isinstance(val, (dict, list))
                    for val in code_result[col]
                    if val is not None
                )
            ]
            if sortable_cols:
                code_result = code_result.sort_values(
                    by=sortable_cols,
                    key=lambda col: col.astype(str),
                ).reset_index(drop=True)
                real_result = real_result.sort_values(
                    by=sortable_cols,
                    key=lambda col: col.astype(str),
                ).reset_index(drop=True)

        # Pivot can produce dtype differences between native pandas
        # (object) and narwhals (StringDtype) for string-valued columns.
        check_dtype = transform.type != TransformType.PIVOT
        pd.testing.assert_frame_equal(
            code_result, real_result, check_dtype=check_dtype
        )


@pytest.mark.skipif(
    not DependencyManager.pandas.has(), reason="pandas not installed"
)
def test_print_code_expand_dict_nested_dict_pandas() -> None:
    import pandas as pd

    transform = ExpandDictTransform(
        type=TransformType.EXPAND_DICT,
        column_id="dicts",
    )
    transformations = Transformations([transform])
    my_df = pd.DataFrame(
        {
            "dicts": [{"a": 1, "nested": {"x": 2}}, None],
            "other": [10, 20],
        }
    )

    pandas_code = python_print_transforms(
        "my_df",
        list(my_df.columns),
        transformations.transforms,
        python_print_pandas,
    )
    assert pandas_code

    loc = {"pd": pd, "my_df": my_df.copy()}
    exec(pandas_code, {}, loc)
    code_result = loc["my_df_next"]

    nw_df = nw.from_native(my_df.copy(), eager_only=True).lazy()
    result_nw = _apply_transforms(
        nw_df,
        NarwhalsTransformHandler(),
        transformations,
    )
    real_result = result_nw.collect().to_native().reset_index(drop=True)

    pd.testing.assert_frame_equal(
        code_result.reset_index(drop=True),
        real_result,
    )

    assert list(code_result.columns) == ["a", "nested", "other"]


@pytest.mark.skipif(
    not DependencyManager.pandas.has(), reason="pandas not installed"
)
def test_print_code_expand_dict_nan_pandas() -> None:
    import pandas as pd

    transform = ExpandDictTransform(
        type=TransformType.EXPAND_DICT,
        column_id="dicts",
    )
    transformations = Transformations([transform])
    my_df = pd.DataFrame(
        {
            "id": [1, 2, 3, 4, 5],
            "dicts": [{"dicts": 1}, float("nan"), {"dicts": 3}, pd.NA, pd.NaT],
            "other": [10, 20, 30, 40, 50],
        },
        index=[7, 7, 8, 9, 9],
    )

    pandas_code = python_print_transforms(
        "my_df",
        list(my_df.columns),
        transformations.transforms,
        python_print_pandas,
    )
    assert pandas_code

    source = my_df.copy()
    loc = {"pd": pd, "my_df": source}
    exec(pandas_code, {}, loc)
    pd.testing.assert_frame_equal(source, my_df)
    result = loc["my_df_next"]
    assert isinstance(result, pd.DataFrame)
    actual = _apply_transforms(
        nw.from_native(my_df, eager_only=True).lazy(),
        NarwhalsTransformHandler(),
        transformations,
    )
    expected = pd.DataFrame(
        {
            "id": [1, 2, 3, 4, 5],
            "dicts": [1, None, 3, None, None],
            "other": [10, 20, 30, 40, 50],
        },
        index=[7, 7, 8, 9, 9],
    )
    pd.testing.assert_frame_equal(result, expected)
    pd.testing.assert_frame_equal(actual.collect().to_native(), expected)


@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"d\nx": [{"value": 1}], "d x": [{"other": 2}]},
        include=["pandas", "polars", "ibis"],
    ),
)
def test_print_code_expand_dict_exact_column_name(df: DataFrameType) -> None:
    frame, _ = make_lazy(df)
    transform = ExpandDictTransform(
        type=TransformType.EXPAND_DICT, column_id="d\nx"
    )
    code = NarwhalsTransformHandler.as_python_code(
        frame, "df", frame.collect_schema().names(), [transform]
    )
    assert code
    loc: dict[str, Any] = {"df": df}
    if nw.dependencies.is_pandas_dataframe(df):
        import pandas as pd

        loc["pd"] = pd
    exec(code, {}, loc)
    expanded, _ = make_lazy(loc["df_next"])
    result = expanded.collect()
    assert result.columns == ["value", "d x"]
    assert result.rows() == [(1, {"other": 2})]


def test_print_code_expand_dict_invalid_pandas_column() -> None:
    pd = pytest.importorskip("pandas")
    df = pd.DataFrame({"details": [{"x": 1}, 2]})
    transform = ExpandDictTransform(
        type=TransformType.EXPAND_DICT, column_id="details"
    )
    code = python_print_transforms(
        "df", list(df.columns), [transform], python_print_pandas
    )
    with pytest.raises(ValueError, match="details"):
        exec(code, {}, {"pd": pd, "df": df})


@pytest.mark.parametrize("backend", ["pandas", "ibis"])
def test_print_code_expand_dict_collision(backend: str) -> None:
    pd = pytest.importorskip("pandas")
    df = pd.DataFrame({"id": [1], "d": [{"id": 2}]})
    if backend == "ibis":
        ibis = pytest.importorskip("ibis")
        df = ibis.memtable(
            df, schema={"id": "int64", "d": "struct<id: int64>"}
        )
    transform = ExpandDictTransform(
        type=TransformType.EXPAND_DICT, column_id="d"
    )
    code = python_print_transforms(
        "df",
        list(df.columns),
        [transform],
        python_print_pandas if backend == "pandas" else python_print_ibis,
    )
    with pytest.raises(ValueError, match="duplicate existing columns"):
        exec(code, {}, {"pd": pd, "df": df})


# The values here are valid strings that are also regexes: "a.c" matches
# "abc" when interpreted as a regex, and "(" is not a valid regex at all. If
# `contains` is emitted without a literal flag, the generated pandas code
# diverges from the widget (or raises), so this test fails.
@pytest.mark.parametrize("value", ["a.c", "("])
@pytest.mark.skipif(
    not DependencyManager.pandas.has(), reason="pandas not installed"
)
def test_print_code_contains_is_literal_pandas(value: str) -> None:
    import pandas as pd

    my_df = pd.DataFrame({"strings": ["abc", "a.c", "f(x)", "zzz"]})

    transformations = Transformations(
        [
            FilterRowsTransform(
                type=TransformType.FILTER_ROWS,
                operation="keep_rows",
                where=FilterGroup(
                    type="group",
                    operator="and",
                    children=[
                        FilterCondition(
                            type="condition",
                            column_id="strings",
                            operator="contains",
                            value=value,
                        )
                    ],
                ),
            )
        ]
    )

    pandas_code = python_print_transforms(
        "my_df",
        list(my_df.columns),
        transformations.transforms,
        python_print_pandas,
    )

    loc = {"pd": pd, "my_df": my_df.copy()}
    exec(pandas_code, {}, loc)
    code_result = loc["my_df_next"]

    nw_df = nw.from_native(my_df.copy(), eager_only=True).lazy()
    real_result = (
        _apply_transforms(
            nw_df,
            NarwhalsTransformHandler(),
            transformations,
        )
        .collect()
        .to_native()
        .reset_index(drop=True)
    )

    pd.testing.assert_frame_equal(
        code_result.reset_index(drop=True),
        real_result,
    )


@given(
    transform=create_transform_strategy(
        defined_column_id,
        string_column_id=st.just("strings"),
        bool_column_id=st.just("booleans"),
        comparison_column_id=st.sampled_from(
            ["integers", "floats", "dates", "times", "datetimes"]
        ),
        list_column_id=st.just("strings"),
        df_size=3,
    )
)
@example(
    transform=SortColumnTransform(
        type=TransformType.SORT_COLUMN,
        column_id="dates",
        ascending=False,
        na_position="first",
    )
)
@example(
    transform=PivotTransform(
        type=TransformType.PIVOT,
        column_ids=["strings"],
        index_column_ids=["integers"],
        value_column_ids=["floats"],
        aggregation="median",
    )
)
@example(
    transform=SampleRowsTransform(
        type=TransformType.SAMPLE_ROWS, n=2, seed=42, replace=False
    )
)
@example(
    transform=SampleRowsTransform(
        type=TransformType.SAMPLE_ROWS, n=5, seed=42, replace=True
    )
)
@settings(deadline=None)
@pytest.mark.skipif(
    not DependencyManager.polars.has(), reason="polars not installed"
)
def test_print_code_result_matches_actual_transform_polars(
    transform: Transform,
):
    import polars as pl
    import polars.testing as pl_testing

    transformations = Transformations([transform])

    my_df = pl.DataFrame(
        {
            "strings": ["a", "b", "c"],
            "integers": [1, 2, 3],
            "floats": [1.0, 2.0, 3.0],
            "booleans": [True, False, True],
            "dates": [datetime.date(2021, 1, 1)] * 3,
            "times": [datetime.time(0, 0, 0)] * 3,
            "datetimes": [datetime.datetime(2021, 1, 1)] * 3,
            "mixed": [1, 2, 3],
            "dicts": [{"a": 1}, {"b": 2}, {"c": 3}],
            "lists": [[1, 2], [3, 4], [5, 6]],
        },
    )

    assume(transform.type != TransformType.SHUFFLE_ROWS)
    if transform.type == TransformType.SAMPLE_ROWS:
        assume(0 <= transform.seed < 2**64)

    # Ignore date, time, datetime columns in filter rows
    if transform.type == TransformType.FILTER_ROWS:
        assume(
            not any(
                condition.column_id in {"dates", "times", "datetimes"}
                for condition in transform.where.children
            )
        )
    # Only explode columns for lists
    if transform.type == TransformType.EXPLODE_COLUMNS:
        assume(all(column_id == "lists" for column_id in transform.column_ids))
    # Only expand dict for dicts
    if transform.type == TransformType.EXPAND_DICT:
        assume("dicts" == transform.column_id)
    # Don't sort on dicts or lists
    if transform.type == TransformType.SORT_COLUMN:
        assume(transform.column_id not in {"dicts", "lists"})
    # Skip aggregation
    # TODO: unimplemented
    if transform.type == TransformType.AGGREGATE:
        assume(False)
    # Don't group by unhashable types (lists, dicts) as ordering is non-deterministic
    if transform.type == TransformType.GROUP_BY:
        assume(
            not any(
                column_id in {"lists", "dicts"}
                for column_id in transform.column_ids
            )
        )
        # When aggregation_column_ids is empty, all remaining columns become
        # aggregation columns. sum/mean fail on non-numeric columns (strings, etc.)
        if not transform.aggregation_column_ids and transform.aggregation in {
            "sum",
            "mean",
        }:
            assume(False)
        # Polars does not support sum/mean/median on string or other non-numeric columns
        if transform.aggregation in {"sum", "mean", "median"}:
            if not transform.aggregation_column_ids:
                assume(False)  # all columns used; would include strings
            else:
                numeric_only = {"integers", "floats", "mixed"}
                assume(
                    all(
                        col in numeric_only
                        for col in transform.aggregation_column_ids
                    )
                )
    if transform.type == TransformType.PIVOT:
        assume(
            (
                set(transform.column_ids) & set(transform.index_column_ids)
                == set()
            )
            and (
                set(transform.column_ids) & set(transform.value_column_ids)
                == set()
            )
            and (
                set(transform.index_column_ids)
                & set(transform.value_column_ids)
                == set()
            )
        )
        # Exclude lists, dicts, datetimes from pivot columns
        assume(
            not any(
                column_id in {"lists", "dicts", "datetimes"}
                for column_id in transform.column_ids
            )
        )
        assume(
            not any(
                column_id in {"lists", "dicts", "datetimes"}
                for column_id in transform.index_column_ids
            )
        )
        assume(
            not any(
                column_id in {"lists", "dicts", "datetimes"}
                for column_id in transform.value_column_ids
            )
        )
        # Exclude booleans from pivot column_ids - polars uses lowercase (true/false)
        # while narwhals uses Python's str() which gives True/False
        assume(
            not any(
                column_id == "booleans" for column_id in transform.column_ids
            )
        )
        # When value_column_ids is empty, all remaining columns become values.
        # sum/mean fail on non-numeric columns; median on lists can panic
        # in Polars' streaming engine.
        if not transform.value_column_ids and transform.aggregation in {
            "sum",
            "mean",
            "median",
        }:
            assume(False)
        # Polars does not support sum/mean on string or other non-numeric columns
        if (
            transform.aggregation in {"sum", "mean"}
            and transform.value_column_ids
        ):
            numeric_only = {"integers", "floats", "mixed"}
            assume(
                not any(
                    col not in numeric_only
                    for col in transform.value_column_ids
                )
            )

    # Polars
    polars_code = python_print_transforms(
        "my_df", my_df.columns, transformations.transforms, python_print_polars
    )
    assert polars_code

    try:
        loc = {"pl": pl, "my_df": my_df.clone()}
        exec(polars_code, globals(), loc)
        code_result = loc.get("my_df_next")
    except Exception as code_error:
        code_result = code_error

    try:
        nw_df = nw.from_native(my_df.clone(), eager_only=True).lazy()
        result_nw = _apply_transforms(
            nw_df,
            NarwhalsTransformHandler(),
            transformations,
        )
        real_result = result_nw.collect().to_native()
    except Exception as real_error:
        real_result = real_error

    if isinstance(code_result, Exception) or isinstance(
        real_result, Exception
    ):
        # Allow different error types between polars and narwhals
        import polars.exceptions as pl_exc

        if isinstance(
            real_result, nw.exceptions.DuplicateError
        ) and isinstance(code_result, pl_exc.DuplicateError):
            # Both raised duplicate errors, just different types - this is OK
            return
        if isinstance(real_result, nw.exceptions.DuplicateError):
            # Polars raised DuplicateError from the generated code
            # but narwhals also raised DuplicateError - this is OK
            assert isinstance(code_result, pl_exc.DuplicateError)
            return
        if isinstance(
            real_result, nw.exceptions.InvalidOperationError
        ) and isinstance(code_result, pl_exc.InvalidOperationError):
            # Both raised invalid operation errors, just different types - this is OK
            return
        if isinstance(real_result, nw.exceptions.InvalidOperationError):
            # Polars may allow some operations that narwhals doesn't
            # If narwhals raised InvalidOperationError, just skip comparison
            return
        assert type(code_result) is type(real_result)
        assert str(code_result) == str(real_result)
    else:
        # If series, convert to dataframe
        if isinstance(code_result, pl.Series):
            code_result = code_result.to_frame()
        if isinstance(real_result, pl.Series):
            real_result = real_result.to_frame()

        # For pivot transform the column order can be different, enforce column order by sorting.
        if transform.type == TransformType.PIVOT:
            code_result = code_result.select(
                *sorted(code_result.collect_schema().names())
            )
            real_result = real_result.select(
                *sorted(real_result.collect_schema().names())
            )

        code_result = cast(pl.DataFrame, code_result)
        # Compare column names
        assert code_result.columns == real_result.columns

        # For group_by transforms, the row order might differ even with maintain_order=True
        # Sort both dataframes by all columns before comparing
        # Note: We exclude grouping by unhashable types (lists, dicts) via assume() above,
        # so all columns should be sortable
        if transform.type == TransformType.GROUP_BY:
            import polars.datatypes as pl_dtypes

            sortable_cols = [
                col
                for col in code_result.columns
                if code_result[col].dtype
                not in (pl_dtypes.List, pl_dtypes.Struct, pl_dtypes.Object)
            ]
            if sortable_cols:
                code_result = code_result.sort(sortable_cols)
                real_result = real_result.sort(sortable_cols)

        if transform.type == TransformType.SORT_COLUMN:
            # Ties may differ between eager and lazy sorts. Check key order
            # before comparing rows using the fixture's unique string column.
            pl_testing.assert_series_equal(
                code_result[transform.column_id],
                real_result[transform.column_id],
            )
            code_result = code_result.sort("strings")
            real_result = real_result.sort("strings")

        pl_testing.assert_frame_equal(code_result, real_result)


@pytest.mark.skipif(
    not DependencyManager.polars.has(), reason="polars not installed"
)
@pytest.mark.parametrize("lazy", [False, True])
@pytest.mark.parametrize("errors", ["raise", "ignore"])
@pytest.mark.parametrize(
    ("data_type", "values", "expected_values"),
    [
        ("bool", [0, 1, None], [False, True, None]),
        (
            "date",
            ["2026-10-07", None, "2026-10-08"],
            [datetime.date(2026, 10, 7), None, datetime.date(2026, 10, 8)],
        ),
        (
            "datetime64",
            ["2026-10-07 12:34:56.123456", None, "2026-10-08 00:00:00"],
            [
                datetime.datetime(2026, 10, 7, 12, 34, 56, 123456),
                None,
                datetime.datetime(2026, 10, 8),
            ],
        ),
        (
            "datetime64",
            [datetime.date(2026, 10, 7), None],
            [datetime.datetime(2026, 10, 7), None],
        ),
        (
            "date",
            [datetime.datetime(2026, 10, 7, 12), None],
            [datetime.date(2026, 10, 7), None],
        ),
        (
            "datetime64",
            [0, 1_000_000],
            [
                datetime.datetime(1970, 1, 1),
                datetime.datetime(1970, 1, 1, 0, 0, 1),
            ],
        ),
    ],
)
def test_polars_column_conversion_code_matches_runtime(
    lazy: bool,
    errors: Literal["raise", "ignore"],
    data_type: str,
    values: list[str | datetime.date | int | None],
    expected_values: list[datetime.date | bool | None],
) -> None:
    import polars as pl
    import polars.testing as pl_testing

    column = 'event "time"'
    original = pl.DataFrame({column: values, "id": range(len(values))})
    source = original.lazy() if lazy else original
    transform = ColumnConversionTransform(
        type=TransformType.COLUMN_CONVERSION,
        column_id=column,
        data_type=data_type,
        errors=errors,
    )
    runtime = (
        NarwhalsTransformHandler.handle_column_conversion(
            nw.from_native(source).lazy(), transform
        )
        .collect()
        .to_native()
    )
    namespace = {"pl": pl, "df": source}
    exec(
        python_print_transforms(
            "df", original.columns, [transform], python_print_polars
        ),
        namespace,
    )
    generated = namespace["df_next"]
    if lazy:
        generated = generated.collect()
    expected = pl.DataFrame(
        {column: expected_values, "id": range(len(values))}
    )
    pl_testing.assert_frame_equal(runtime, expected)
    pl_testing.assert_frame_equal(generated, expected)
    pl_testing.assert_frame_equal(
        original, pl.DataFrame({column: values, "id": range(len(values))})
    )


@pytest.mark.skipif(
    not DependencyManager.polars.has(), reason="polars not installed"
)
@pytest.mark.parametrize("lazy", [False, True])
@pytest.mark.parametrize("multiple_columns", [False, True])
@pytest.mark.parametrize("empty_frame", [False, True])
def test_polars_explode_code_preserves_empty_and_null_rows(
    lazy: bool, multiple_columns: bool, empty_frame: bool
) -> None:
    import polars as pl
    import polars.testing as pl_testing

    column = 'list "values"'
    original = pl.DataFrame(
        {
            column: [[1, 2], [], None],
            "other": [[3, 4], [], None],
            "id": [0, 1, 2],
        }
    )
    columns = [column, "other"] if multiple_columns else [column]
    expected = pl.DataFrame(
        {
            column: [1, 2, None, None],
            "other": (
                [3, 4, None, None]
                if multiple_columns
                else [[3, 4], [3, 4], [], None]
            ),
            "id": [0, 0, 1, 2],
        }
    )
    if empty_frame:
        original = original.head(0)
        expected = expected.head(0)
    source = original.lazy() if lazy else original
    transform = ExplodeColumnsTransform(
        type=TransformType.EXPLODE_COLUMNS, column_ids=columns
    )
    runtime = NarwhalsTransformHandler.handle_explode_columns(
        nw.from_native(source), transform
    )
    assert isinstance(runtime, nw.LazyFrame) == lazy
    if isinstance(runtime, nw.LazyFrame):
        runtime = runtime.collect()
    runtime = runtime.to_native()
    namespace = {"pl": pl, "df": source}
    exec(
        python_print_transforms(
            "df", original.columns, [transform], python_print_polars
        ),
        namespace,
    )
    generated = namespace["df_next"]
    if lazy:
        generated = generated.collect()
    pl_testing.assert_frame_equal(runtime, expected)
    pl_testing.assert_frame_equal(generated, expected)


@pytest.mark.skipif(
    not DependencyManager.polars.has(), reason="polars not installed"
)
@pytest.mark.parametrize("values", [[], [None, None]])
@pytest.mark.parametrize("data_type", ["date", "datetime64"])
def test_polars_temporal_conversion_without_non_null_values(
    values: list[None], data_type: str
) -> None:
    import polars as pl
    import polars.testing as pl_testing

    source = pl.LazyFrame(
        {"event_time": values}, schema={"event_time": pl.String}
    )
    transform = ColumnConversionTransform(
        type=TransformType.COLUMN_CONVERSION,
        column_id="event_time",
        data_type=data_type,
        errors="raise",
    )
    runtime = (
        NarwhalsTransformHandler.handle_column_conversion(
            nw.from_native(source), transform
        )
        .collect()
        .to_native()
    )
    namespace = {"pl": pl, "df": source}
    exec(
        python_print_transforms(
            "df", ["event_time"], [transform], python_print_polars
        ),
        namespace,
    )
    dtype = pl.Date if data_type == "date" else pl.Datetime
    expected = pl.DataFrame(
        {"event_time": values}, schema={"event_time": dtype}
    )
    pl_testing.assert_frame_equal(runtime, expected)
    pl_testing.assert_frame_equal(namespace["df_next"].collect(), expected)


@pytest.mark.parametrize("generated", [False, True])
@pytest.mark.parametrize("errors", ["raise", "ignore"])
@pytest.mark.parametrize("data_type", ["int64", "bool"])
@pytest.mark.parametrize("column", ["qty", "^count$", "*"])
def test_polars_column_conversion_after_changed_rename(
    generated: bool,
    errors: Literal["raise", "ignore"],
    data_type: str,
    column: str,
) -> None:
    pl = pytest.importorskip("polars")
    source = pl.LazyFrame({"units": ["3"]})
    transforms: list[Transform] = [
        RenameColumnTransform(TransformType.RENAME_COLUMN, "units", "count"),
        ColumnConversionTransform(
            TransformType.COLUMN_CONVERSION, column, data_type, errors
        ),
    ]

    if generated:
        code = python_print_transforms(
            "df", ["units"], transforms, python_print_polars
        )
        with pytest.raises(pl.exceptions.ColumnNotFoundError):
            exec(f"{code}\ndf_next.collect()", {"pl": pl, "df": source})
    else:
        with pytest.raises(nw.exceptions.ColumnNotFoundError):
            _apply_transforms(
                nw.from_native(source),
                NarwhalsTransformHandler(),
                Transformations(transforms),
            ).collect()


@pytest.mark.skipif(
    not DependencyManager.polars.has(), reason="polars not installed"
)
@pytest.mark.parametrize("lazy", [False, True])
@pytest.mark.parametrize("errors", ["raise", "ignore"])
@pytest.mark.parametrize(
    ("column", "other_column"),
    [
        ('event "time"', "other"),
        ("^other$", "other"),
        ("*", "other"),
        ("event\ntime", "event time"),
        ("event\rtime", "event time"),
        ("event\x00time", "eventtime"),
    ],
)
@pytest.mark.parametrize(
    ("data_type", "valid", "expected_value"),
    [
        ("int64", "3", 3),
        ("float64", "3.5", 3.5),
        ("bool", "1", None),
        ("bool", datetime.date(2026, 10, 7), None),
        ("date", "2026-10-07", datetime.date(2026, 10, 7)),
        (
            "datetime64",
            "2026-10-07 12:34:56.123456",
            datetime.datetime(2026, 10, 7, 12, 34, 56, 123456),
        ),
    ],
)
def test_polars_column_conversion_invalid_values(
    lazy: bool,
    errors: Literal["raise", "ignore"],
    column: str,
    other_column: str,
    data_type: str,
    valid: str | datetime.date,
    expected_value: datetime.date | float | None,
) -> None:
    import polars as pl

    values = (
        [valid, None, valid, None]
        if isinstance(valid, datetime.date)
        else ["invalid", valid, None, ""]
    )
    original = pl.DataFrame({column: values, other_column: [1, 2, 3, 4]})
    source = original.lazy() if lazy else original
    transform = ColumnConversionTransform(
        type=TransformType.COLUMN_CONVERSION,
        column_id=column,
        data_type=data_type,
        errors=errors,
    )

    transformed = NarwhalsTransformHandler.handle_column_conversion(
        nw.from_native(source).lazy(), transform
    )
    assert isinstance(transformed, nw.LazyFrame)

    def runtime() -> pl.DataFrame:
        return transformed.collect().to_native()

    def generated() -> pl.DataFrame:
        namespace = {"pl": pl, "df": source}
        exec(
            python_print_transforms(
                "df", original.columns, [transform], python_print_polars
            ),
            namespace,
        )
        result = namespace["df_next"]
        return result.collect() if lazy else result

    for convert, error_types in (
        (
            runtime,
            (nw.exceptions.ComputeError, nw.exceptions.InvalidOperationError),
        ),
        (
            generated,
            (pl.exceptions.ComputeError, pl.exceptions.InvalidOperationError),
        ),
    ):
        if errors == "raise":
            with pytest.raises(error_types):
                convert()
            continue

        expected = original
        if data_type != "bool":
            expected = original.with_columns(
                pl.Series("parsed", [None, expected_value, None, None]).alias(
                    column
                )
            )
        # Older assert_frame_equal treats regex-like column names as patterns.
        actual = convert()
        assert actual.schema == expected.schema
        assert actual.equals(expected)


@pytest.mark.skipif(
    not DependencyManager.polars.has(), reason="polars not installed"
)
def test_print_code_expand_dict_nested_dict_polars() -> None:
    import polars as pl
    import polars.testing as pl_testing

    transform = ExpandDictTransform(
        type=TransformType.EXPAND_DICT,
        column_id="dicts",
    )
    transformations = Transformations([transform])
    my_df = pl.DataFrame(
        {
            "dicts": [{"a": 1, "nested": {"x": 2}}, None],
            "other": [10, 20],
        }
    )

    polars_code = python_print_transforms(
        "my_df",
        my_df.columns,
        transformations.transforms,
        python_print_polars,
    )
    assert polars_code

    loc = {"pl": pl, "my_df": my_df.clone()}
    exec(polars_code, globals(), loc)
    code_result = loc["my_df_next"]

    nw_df = nw.from_native(my_df.clone(), eager_only=True).lazy()
    result_nw = _apply_transforms(
        nw_df,
        NarwhalsTransformHandler(),
        transformations,
    )
    real_result = result_nw.collect().to_native()

    pl_testing.assert_frame_equal(code_result, real_result)

    assert code_result.columns == ["a", "nested", "other"]


# The values here are valid strings that are also regexes: "a.c" matches
# "abc" when interpreted as a regex, and "(" is not a valid regex at all. If
# `contains` is emitted without a literal flag, the generated polars code
# diverges from the widget (or raises), so this test fails.
@pytest.mark.parametrize("value", ["a.c", "("])
@pytest.mark.skipif(
    not DependencyManager.polars.has(), reason="polars not installed"
)
def test_print_code_contains_is_literal_polars(value: str) -> None:
    import polars as pl
    import polars.testing as pl_testing

    my_df = pl.DataFrame({"strings": ["abc", "a.c", "f(x)", "zzz"]})

    transformations = Transformations(
        [
            FilterRowsTransform(
                type=TransformType.FILTER_ROWS,
                operation="keep_rows",
                where=FilterGroup(
                    type="group",
                    operator="and",
                    children=[
                        FilterCondition(
                            type="condition",
                            column_id="strings",
                            operator="contains",
                            value=value,
                        )
                    ],
                ),
            )
        ]
    )

    polars_code = python_print_transforms(
        "my_df",
        my_df.columns,
        transformations.transforms,
        python_print_polars,
    )

    loc = {"pl": pl, "my_df": my_df.clone()}
    exec(polars_code, globals(), loc)
    code_result = loc["my_df_next"]

    nw_df = nw.from_native(my_df.clone(), eager_only=True).lazy()
    real_result = (
        _apply_transforms(
            nw_df,
            NarwhalsTransformHandler(),
            transformations,
        )
        .collect()
        .to_native()
    )

    pl_testing.assert_frame_equal(code_result, real_result)


@given(
    transform=create_transform_strategy(
        defined_column_id,
        string_column_id=st.just("strings"),
        bool_column_id=st.just("booleans"),
        comparison_column_id=st.sampled_from(
            ["integers", "floats", "dates", "times", "datetimes"]
        ),
        list_column_id=st.just("strings"),
        df_size=3,
    )
)
@settings(deadline=None)
@pytest.mark.skipif(
    not DependencyManager.ibis.has(), reason="ibis not installed"
)
@pytest.mark.xfail(reason="Ibis printing code is not well supported")
def test_print_code_result_matches_actual_transform_ibis(
    transform: Transform,
):
    import ibis

    my_df = ibis.memtable(
        {
            "strings": ["a", "b", "c"],
            "integers": [1, 2, 3],
            "floats": [1.0, 2.0, 3.0],
            "booleans": [True, False, True],
            "dates": [datetime.date(2021, 1, 1)] * 3,
            "times": [datetime.time(0, 0, 0)] * 3,
            "datetimes": [datetime.datetime(2021, 1, 1)] * 3,
            "mixed": [1, 2, 3],
            "dicts": [{"a": 1}, {"b": 2}, {"c": 3}],
            "lists": [[1, 2], [3, 4], [5, 6]],
        }
    )

    # Exclude shuffle and sample rows
    assume(
        transform.type
        not in {TransformType.SHUFFLE_ROWS, TransformType.SAMPLE_ROWS}
    )
    # Exclude boolean columns in filter rows
    if transform.type == TransformType.FILTER_ROWS:
        assume(
            not any(
                condition.column_id == "booleans"
                for condition in transform.where.children
            )
        )
    # Skip column conversion with errors='ignore' - ibis coalesce has type precedence issues
    if transform.type == TransformType.COLUMN_CONVERSION:
        assume(transform.errors != "ignore")

    if transform.type == TransformType.PIVOT:
        assume(
            (
                set(transform.column_ids) & set(transform.index_column_ids)
                == set()
            )
            and (
                set(transform.column_ids) & set(transform.value_column_ids)
                == set()
            )
            and (
                set(transform.index_column_ids)
                & set(transform.value_column_ids)
                == set()
            )
        )
        assume(
            not any(
                column_id in {"lists", "dicts", "datetimes"}
                for column_id in transform.column_ids
            )
        )
        assume(
            not any(
                column_id in {"lists", "dicts", "datetimes"}
                for column_id in transform.index_column_ids
            )
        )
        assume(
            not any(
                column_id in {"lists", "dicts", "datetimes"}
                for column_id in transform.value_column_ids
            )
        )

    try:
        nw_df = nw.from_native(my_df).lazy()
        result_nw = _apply_transforms(
            nw_df,
            NarwhalsTransformHandler(),
            Transformations([transform]),
        )
        # Keep as narwhals lazy frame to check if it's an Ibis backend
        real_result = result_nw.collect().to_native()
    except Exception:
        real_result = None

    # Only compare if this passes
    assume(real_result is not None)

    assert real_result is not None

    ibis_code = python_print_transforms(
        "my_df",
        list(my_df.columns),
        [transform],
        python_print_ibis,
    )
    assert ibis_code

    loc = {"ibis": ibis, "my_df": my_df}
    exec(ibis_code, {}, loc)
    code_result = loc.get("my_df_next")

    # For pivot transform the column order can be different, enforce column order by sorting.
    if transform.type == TransformType.PIVOT:
        code_result = code_result.select(*sorted(code_result.columns))
        real_result = real_result.select(*sorted(real_result.columns))

    print("code_result", code_result)
    print("real_result", real_result)

    assert real_result is not None
    assert code_result is not None


@pytest.mark.skipif(
    not DependencyManager.pandas.has() or not DependencyManager.polars.has(),
    reason="pandas or polars not installed",
)
class TestCombinedTransforms:
    @pytest.fixture
    def sample_data(self):
        return {"a": [1, 2, 3], "b": [4, 5, 6], "c": [7, 8, 9]}

    @pytest.fixture
    def pd_dataframe(self, sample_data):
        import pandas as pd

        return pd.DataFrame(sample_data)

    @pytest.fixture
    def pl_dataframe(self, sample_data):
        import polars as pl

        return pl.DataFrame(sample_data)

    def _test_transforms(
        self, df: pl.DataFrame | pd.DataFrame, transforms: Transformations
    ):
        import pandas as pd
        import pandas.testing as pd_testing
        import polars as pl
        import polars.testing as pl_testing

        if isinstance(df, pl.DataFrame):
            print_func = python_print_polars
            testing_func = pl_testing.assert_frame_equal
            df_copy = df.clone()
        elif isinstance(df, pd.DataFrame):
            print_func = python_print_pandas
            testing_func = pd_testing.assert_frame_equal
            df_copy = df.copy()

        # Convert to narwhals and apply transforms
        nw_df = nw.from_native(df_copy, eager_only=True).lazy()
        result_nw = _apply_transforms(
            nw_df, NarwhalsTransformHandler(), transforms
        )
        result = result_nw.collect().to_native()

        code = python_print_transforms(
            "df", df.columns, transforms.transforms, print_func
        )

        # Apply code
        if isinstance(df, pl.DataFrame):
            loc = {"pl": pl, "df": df.clone()}
            exec(code, globals(), loc)
        elif isinstance(df, pd.DataFrame):
            loc = {"pd": pd, "df": df.copy()}
            exec(code, {}, loc)

        assert loc.get("df_next") is not None

        # Get the results
        code_result = loc.get("df_next")

        # For group_by transforms, the row order might differ even with maintain_order=True
        # Sort both dataframes by all columns before comparing
        has_groupby = any(
            t.type == TransformType.GROUP_BY for t in transforms.transforms
        )
        if has_groupby:
            if isinstance(code_result, pl.DataFrame):
                import polars.datatypes as pl_dtypes

                # Filter out columns with unhashable types (dicts, lists)
                sortable_cols = [
                    col
                    for col in code_result.columns
                    if code_result[col].dtype
                    not in (pl_dtypes.List, pl_dtypes.Struct, pl_dtypes.Object)
                ]
                if sortable_cols:
                    code_result = code_result.sort(sortable_cols)
                    result = result.sort(sortable_cols)
            elif isinstance(code_result, pd.DataFrame):
                # Filter out columns with unhashable types (dicts, lists)
                sortable_cols = [
                    col
                    for col in code_result.columns
                    if not any(
                        isinstance(val, (dict, list))
                        for val in code_result[col]
                        if val is not None
                    )
                ]
                if sortable_cols:
                    code_result = code_result.sort_values(
                        by=sortable_cols
                    ).reset_index(drop=True)
                    result = result.sort_values(by=sortable_cols).reset_index(
                        drop=True
                    )

        # Test that the result matches the actual result
        testing_func(code_result, result)

    def test_select_then_group_by(
        self, pl_dataframe: pl.DataFrame, pd_dataframe: pd.DataFrame
    ):
        # Apply a select, then a group by
        transforms = Transformations(
            [
                SelectColumnsTransform(
                    type=TransformType.SELECT_COLUMNS,
                    column_ids=["a", "b"],
                ),
                GroupByTransform(
                    type=TransformType.GROUP_BY,
                    column_ids=["a"],
                    drop_na=False,
                    aggregation="sum",
                    aggregation_column_ids=["b"],
                ),
            ]
        )

        self._test_transforms(pl_dataframe, transforms)
        self._test_transforms(pd_dataframe, transforms)

    def test_select_rename_groupby(
        self, pl_dataframe: pl.DataFrame, pd_dataframe: pd.DataFrame
    ):
        transforms = Transformations(
            [
                SelectColumnsTransform(
                    type=TransformType.SELECT_COLUMNS,
                    column_ids=["a", "b"],
                ),
                RenameColumnTransform(
                    type=TransformType.RENAME_COLUMN,
                    column_id="a",
                    new_column_id="x",
                ),
                GroupByTransform(
                    type=TransformType.GROUP_BY,
                    column_ids=["x"],
                    drop_na=False,
                    aggregation="mean",
                    aggregation_column_ids=["b"],
                ),
            ]
        )
        self._test_transforms(pl_dataframe, transforms)
        self._test_transforms(pd_dataframe, transforms)

    def test_select_then_aggregate(
        self, pl_dataframe: pl.DataFrame, pd_dataframe: pd.DataFrame
    ):
        """Test select columns followed by aggregate transform."""
        transforms = Transformations(
            [
                SelectColumnsTransform(
                    type=TransformType.SELECT_COLUMNS,
                    column_ids=["a", "b", "c"],
                ),
                AggregateTransform(
                    type=TransformType.AGGREGATE,
                    column_ids=["a", "b"],
                    aggregations=["sum"],
                ),
            ]
        )

        self._test_transforms(pl_dataframe, transforms)
        self._test_transforms(pd_dataframe, transforms)

    @pytest.mark.parametrize("backend", ["pandas", "polars"])
    def test_pivot_null_keys(self, backend: str):
        import pandas as pd
        import polars as pl

        data = {
            "store": [None, 1.0, 1.0],
            "region": ["west", "east", "east"],
            "quarter": ["q1", "q1", "q2"],
            "channel": [None, None, "web"],
            "amount": [7.0, 4.0, 6.0],
        }
        df = pd.DataFrame(data) if backend == "pandas" else pl.DataFrame(data)
        transform = PivotTransform(
            type=TransformType.PIVOT,
            column_ids=["quarter", "channel"],
            index_column_ids=["store", "region"],
            value_column_ids=["amount"],
            aggregation="sum",
        )
        self._test_transforms(df, Transformations([transform]))

    @pytest.mark.parametrize("backend", ["pandas", "polars"])
    def test_pivot_null_label_collision(self, backend: str):
        import pandas as pd
        import polars as pl

        data = {"i": [1, 1], "k": [None, "None"], "v": [7, 10]}
        df = pd.DataFrame(data) if backend == "pandas" else pl.DataFrame(data)
        transform = PivotTransform(
            TransformType.PIVOT, ["k"], ["i"], ["v"], "sum"
        )
        select = SelectColumnsTransform(
            TransformType.SELECT_COLUMNS, ["v_None_sum", "v_None__sum"]
        )
        self._test_transforms(df, Transformations([transform, select]))

    @pytest.mark.parametrize("backend", ["pandas", "polars"])
    def test_pivot_composite_null_label_collision(self, backend: str):
        import pandas as pd
        import polars as pl

        data = {
            "i": [1, 1],
            "k": [None, "None_a"],
            "l": ["a_b", "b"],
            "v": [10, 7],
        }
        df = pd.DataFrame(data) if backend == "pandas" else pl.DataFrame(data)
        pivot = PivotTransform(
            TransformType.PIVOT, ["k", "l"], ["i"], ["v"], "sum"
        )
        select = SelectColumnsTransform(
            TransformType.SELECT_COLUMNS, ["v_None_a_b_sum", "v_None_a_b__sum"]
        )
        self._test_transforms(df, Transformations([pivot, select]))

    @pytest.mark.parametrize("backend", ["pandas", "polars"])
    def test_pivot_value_column_collision(self, backend: str):
        import pandas as pd
        import polars as pl

        data = {
            "i": [1, 1],
            "k": ["net_None", None],
            "sales": [10, 7],
            "sales_net": [30, 40],
        }
        df = pd.DataFrame(data) if backend == "pandas" else pl.DataFrame(data)
        pivot = PivotTransform(
            TransformType.PIVOT, ["k"], ["i"], ["sales", "sales_net"], "sum"
        )
        select = SelectColumnsTransform(
            TransformType.SELECT_COLUMNS,
            ["sales_net_None_sum", "sales_net_None__sum"],
        )
        transforms = Transformations([pivot, select])
        result = _apply_transforms(
            nw.from_native(df).lazy(), NarwhalsTransformHandler(), transforms
        )
        assert result.collect().rows() == [(10, 40)]
        self._test_transforms(df, transforms)

    def test_pandas_pivot_object_integer_index(self):
        import pandas as pd

        df = pd.DataFrame(
            {
                "i": pd.Series([2**53, None, 2**53 + 1], dtype=object),
                "k": ["x"] * 3,
                "v": [3, 4, 5],
            }
        )
        pivot = PivotTransform(TransformType.PIVOT, ["k"], ["i"], ["v"], "sum")
        code = python_print_transforms(
            "df", list(df.columns), [pivot], python_print_pandas
        )
        loc = {"df": df, "pd": pd}
        exec(code, {}, loc)
        result = loc["df_next"]
        assert pd.isna(result["i"].iloc[0])
        assert result["i"].tolist()[1:] == [2**53, 2**53 + 1]
        assert result["v_x_sum"].tolist() == [4, 3, 5]

    def test_pandas_pivot_object_integer_labels(self):
        import pandas as pd

        df = pd.DataFrame(
            {
                "i": [1, 1, 1],
                "k": pd.Series([1, None, 2], dtype=object),
                "v": [3, 4, 5],
            }
        )
        pivot = PivotTransform(TransformType.PIVOT, ["k"], ["i"], ["v"], "sum")
        select = SelectColumnsTransform(
            TransformType.SELECT_COLUMNS, ["v_1_sum", "v_None_sum", "v_2_sum"]
        )
        self._test_transforms(df, Transformations([pivot, select]))

    @pytest.mark.parametrize("backend", ["pandas", "polars"])
    def test_pivot_reserves_all_index_names(self, backend: str):
        import pandas as pd
        import polars as pl

        index = ["v_None__sum", "v_None___sum"]
        data = {
            index[0]: [1, 1],
            index[1]: [2, 2],
            "k": ["None", None],
            "v": [10, 7],
        }
        df = pd.DataFrame(data) if backend == "pandas" else pl.DataFrame(data)
        pivot = PivotTransform(TransformType.PIVOT, ["k"], index, ["v"], "sum")
        select = SelectColumnsTransform(
            TransformType.SELECT_COLUMNS,
            [*index, "v_None_sum", "v_None____sum"],
        )
        transforms = Transformations([pivot, select])
        result = _apply_transforms(
            nw.from_native(df).lazy(), NarwhalsTransformHandler(), transforms
        )
        assert result.collect().rows() == [(1, 2, 10, 7)]
        self._test_transforms(df, transforms)

    def test_polars_pivot_nanosecond_keys(self):
        import polars as pl

        df = pl.DataFrame(
            {
                "i": [1, 1, 1],
                "k": pl.Series([1, 2, None], dtype=pl.Datetime("ns")),
                "v": [10, 7, 4],
            }
        )
        pivot = PivotTransform(TransformType.PIVOT, ["k"], ["i"], ["v"], "sum")
        result = NarwhalsTransformHandler.handle_pivot(
            nw.from_native(df.lazy()), pivot
        )
        assert result.collect().rows() == [(1, 4, 10, 7)]
        self._test_transforms(df, Transformations([pivot]))

    def test_polars_pivot_index_named_none(self):
        import polars as pl

        df = pl.DataFrame({"None": [1, 1], "k": [None, "x"], "v": [7, 10]})
        pivot = PivotTransform(
            TransformType.PIVOT, ["k"], ["None"], ["v"], "sum"
        )
        self._test_transforms(df, Transformations([pivot]))

    def test_pivot_datetime_then_select(self):
        import pandas as pd

        df = pd.DataFrame(
            {
                "i": [1, 1],
                "k": pd.date_range("2020-01-01", periods=2),
                "v": [1, 2],
            }
        )
        transforms = Transformations(
            [
                PivotTransform(
                    TransformType.PIVOT, ["k"], ["i"], ["v"], "sum"
                ),
                SelectColumnsTransform(
                    TransformType.SELECT_COLUMNS,
                    ["i", "v_2020-01-01 00:00:00_sum"],
                ),
            ]
        )
        self._test_transforms(df, transforms)

    def test_pivot_count_fills_null_with_zero(self):
        """Test that pivot with count aggregation fills null values with 0.

        When pivoting, some combinations may not exist in the data, resulting
        in null values. For count and sum aggregations, these should be filled
        with 0 to match narwhals behavior.
        """
        import pandas as pd
        import polars as pl

        # Create data where pivot will produce nulls
        # Only 'x' has values for group 'a', only 'y' has values for group 'b'
        pd_df = pd.DataFrame(
            {
                "group": ["a", "a", "b", "b"],
                "category": ["x", "x", "y", "y"],
                "value": [1, 2, 3, 4],
            }
        )
        pl_df = pl.DataFrame(
            {
                "group": ["a", "a", "b", "b"],
                "category": ["x", "x", "y", "y"],
                "value": [1, 2, 3, 4],
            }
        )

        transforms = Transformations(
            [
                PivotTransform(
                    type=TransformType.PIVOT,
                    column_ids=["category"],
                    index_column_ids=["group"],
                    aggregation="count",
                    value_column_ids=["value"],
                ),
            ]
        )

        self._test_transforms(pd_df, transforms)
        self._test_transforms(pl_df, transforms)

    def test_pivot_sum_fills_null_with_zero(self):
        """Test that pivot with sum aggregation fills null values with 0."""
        import pandas as pd
        import polars as pl

        pd_df = pd.DataFrame(
            {
                "group": ["a", "a", "b", "b"],
                "category": ["x", "x", "y", "y"],
                "value": [1, 2, 3, 4],
            }
        )
        pl_df = pl.DataFrame(
            {
                "group": ["a", "a", "b", "b"],
                "category": ["x", "x", "y", "y"],
                "value": [1, 2, 3, 4],
            }
        )

        transforms = Transformations(
            [
                PivotTransform(
                    type=TransformType.PIVOT,
                    column_ids=["category"],
                    index_column_ids=["group"],
                    aggregation="sum",
                    value_column_ids=["value"],
                ),
            ]
        )

        self._test_transforms(pd_df, transforms)
        self._test_transforms(pl_df, transforms)
