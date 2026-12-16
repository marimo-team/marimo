from __future__ import annotations

import csv
import datetime
import decimal
import io
import json
import math
import unittest
from enum import Enum
from math import isnan
from typing import Any

import narwhals.stable.v2 as nw
import pytest

from marimo._data.models import ColumnStats
from marimo._dependencies.dependencies import DependencyManager
from marimo._output.data.data import BIGINT_KEY
from marimo._plugins.ui._impl.table import SortArgs
from marimo._plugins.ui._impl.tables.format import FormatMapping
from marimo._plugins.ui._impl.tables.polars_table import (
    PolarsTableManagerFactory,
)
from marimo._plugins.ui._impl.tables.table_manager import TableManager
from marimo._utils.platform import is_windows
from tests.mocks import snapshotter

HAS_DEPS = DependencyManager.polars.has()

snapshot = snapshotter(__file__)


@pytest.mark.requires("polars")
@pytest.mark.parametrize("lazy", [False, True])
@pytest.mark.parametrize("separator", [",", "\t"])
@pytest.mark.parametrize("empty", [False, True])
def test_map_csv_export(lazy: bool, separator: str, empty: bool) -> None:
    import polars as pl

    map_dtype = getattr(pl, "Map", None)
    if map_dtype is None:
        pytest.skip("Map dtype requires Polars 2")

    source = pl.DataFrame(
        {
            "id": [0, 1, 2],
            "text": pl.Series(
                [{'a,"\n': "こんにちは", "null": None}, {}, None],
                dtype=map_dtype(pl.String, pl.String),
            ),
            "nested": pl.Series(
                [{42: {"values": [1, 2]}}, {}, None],
                dtype=map_dtype(
                    pl.Int64, pl.Struct({"values": pl.List(pl.Int64)})
                ),
            ),
            "binary": pl.Series(
                [{1: b"abc"}, {}, None], dtype=map_dtype(pl.Int64, pl.Binary)
            ),
        }
    )
    if empty:
        source = source.head(0)
    manager = PolarsTableManagerFactory.create()(
        source.lazy() if lazy else source
    )
    exported = manager.to_csv_str(separator=separator)
    rows = list(csv.DictReader(io.StringIO(exported), delimiter=separator))
    decoded = [
        {
            key: json.loads(value) if value else None
            for key, value in row.items()
        }
        for row in rows
    ]
    assert decoded == (
        []
        if empty
        else [
            {
                "id": 0,
                "text": [
                    {"key": 'a,"\n', "value": "こんにちは"},
                    {"key": "null", "value": None},
                ],
                "nested": [{"key": 42, "value": {"values": [1, 2]}}],
                "binary": [{"key": 1, "value": "abc"}],
            },
            {"id": 1, "text": [], "nested": [], "binary": []},
            {"id": 2, "text": None, "nested": None, "binary": None},
        ]
    )
    assert manager.collect().equals(source)


@pytest.mark.requires("polars", "pyarrow")
def test_map_csv_preserves_repeated_keys() -> None:
    import polars as pl
    import pyarrow as pa

    if not hasattr(pl, "Map"):
        pytest.skip("Map dtype requires Polars 2")
    values = pa.array(
        [[("a", 1), ("a", 2)]], type=pa.map_(pa.string(), pa.int64())
    )
    source = pl.from_arrow(pa.table({"value": values}))
    manager = PolarsTableManagerFactory.create()(source)
    row = next(csv.DictReader(io.StringIO(manager.to_csv_str())))
    assert json.loads(row["value"]) == [
        {"key": "a", "value": 1},
        {"key": "a", "value": 2},
    ]


@pytest.mark.requires("polars")
@pytest.mark.parametrize("lazy", [False, True])
@pytest.mark.parametrize(
    "case", ["floats", "float_keys", "nested", "fallback"]
)
def test_map_csv_non_finite_values(lazy: bool, case: str) -> None:
    import polars as pl

    map_dtype = getattr(pl, "Map", None)
    if map_dtype is None:
        pytest.skip("Map dtype requires Polars 2")

    numbers = [1.5, float("nan"), float("inf"), float("-inf"), None]
    values: dict[object, object]
    expected: list[dict[str, object]]
    if case == "floats":
        dtype = map_dtype(pl.String, pl.Float64)
        values = dict(
            zip(
                ["finite", "nan", "inf", "negative_inf", "null"],
                numbers,
                strict=True,
            )
        )
        expected = [
            {"key": key, "value": 1.5 if key == "finite" else None}
            for key in values
        ]
    elif case == "float_keys":
        dtype = map_dtype(pl.Float64, pl.String)
        values = {float("inf"): "positive", float("-inf"): "negative"}
        expected = [
            {"key": None, "value": "positive"},
            {"key": None, "value": "negative"},
        ]
    else:
        fields: dict[str, pl.DataType | type[pl.DataType]] = {
            "numbers": pl.List(pl.Float64)
        }
        nested: dict[str, object] = {"numbers": numbers}
        expected_value: dict[str, object] = {
            "numbers": [1.5, None, None, None, None]
        }
        if case == "fallback":
            fields["binary"] = pl.Binary
            nested["binary"] = b"abc"
            expected_value["binary"] = "abc"
        dtype = map_dtype(pl.String, pl.Struct(fields))
        values = {"nested": nested}
        expected = [{"key": "nested", "value": expected_value}]

    source = pl.DataFrame(
        {"id": [0, 1, 2], "value": pl.Series([values, {}, None], dtype=dtype)}
    )
    manager = PolarsTableManagerFactory.create()(
        source.lazy() if lazy else source
    )
    rows = list(csv.DictReader(io.StringIO(manager.to_csv_str())))

    def reject_constant(value: str) -> None:
        pytest.fail(f"Invalid JSON constant: {value}")

    assert [
        json.loads(row["value"], parse_constant=reject_constant)
        if row["value"]
        else None
        for row in rows
    ] == [expected, [], None]
    assert manager.collect().equals(source)


@pytest.mark.requires("polars")
@pytest.mark.parametrize("nested", [False, True])
def test_map_csv_native_conversion(
    monkeypatch: pytest.MonkeyPatch, nested: bool
) -> None:
    import polars as pl

    map_dtype = getattr(pl, "Map", None)
    if map_dtype is None:
        pytest.skip("Map dtype requires Polars 2")
    dtype = (
        map_dtype(pl.Int64, pl.List(pl.Int64)) if nested else pl.List(pl.Int64)
    )
    value = {42: [1, 2]} if nested else [1, 2]
    source = pl.DataFrame(
        {
            "value": pl.Series(
                [{1: value}, {}, None],
                dtype=map_dtype(pl.Int64, dtype),
            )
        }
    )
    manager = PolarsTableManagerFactory.create()(source)

    def reject_to_list(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("Native Map export must not materialize Python values")

    monkeypatch.setattr(pl.Series, "to_list", reject_to_list)
    rows = list(csv.reader(io.StringIO(manager.to_csv_str())))
    encoded = (
        '[{"key":1,"value":[{"key":42,"value":[1,2]}]}]'
        if nested
        else '[{"key":1,"value":[1,2]}]'
    )
    assert rows == [["value"], [encoded], ["[]"], []]


@pytest.mark.requires("polars", "pyarrow")
@pytest.mark.parametrize("wrapper", ["direct", "struct", "list", "array"])
@pytest.mark.parametrize("non_finite", [False, True])
@pytest.mark.parametrize("fallback", [False, True])
def test_map_csv_nested_keys(
    wrapper: str, non_finite: bool, fallback: bool
) -> None:
    import polars as pl
    import pyarrow as pa

    if not hasattr(pl, "Map"):
        pytest.skip("Map dtype requires Polars 2")
    keys = (
        [float("inf"), float("-inf"), float("nan")] if non_finite else [42, 42]
    )
    inner_type = pa.map_(
        pa.float64() if non_finite else pa.int64(), pa.int64()
    )
    entries = [(key, index) for index, key in enumerate(keys)]
    expected_entries = [
        {"key": None if non_finite else key, "value": index}
        for index, key in enumerate(keys)
    ]
    value: object = entries
    expected: object = expected_entries
    value_type = inner_type
    if wrapper == "struct":
        value_type = pa.struct({"inner": inner_type, "other": pa.string()})
        value = {"inner": entries, "other": None}
        expected = {"inner": expected_entries, "other": None}
    elif wrapper in ("list", "array"):
        value_type = (
            pa.list_(inner_type, 3)
            if wrapper == "array"
            else pa.list_(inner_type)
        )
        value = [entries, [], None]
        expected = [expected_entries, [], None]
    if fallback:
        value_type = pa.struct({"nested": value_type, "binary": pa.binary()})
        value = {"nested": value, "binary": b"abc"}
        expected = {"nested": expected, "binary": "abc"}
    source = pl.from_arrow(
        pa.table(
            {
                "value": pa.array(
                    [[("outer", value)], [], None, [("outer", None)]],
                    type=pa.map_(pa.string(), value_type),
                ),
                "id": [0, 1, 2, 3],
            }
        )
    )
    manager = PolarsTableManagerFactory.create()(source)
    rows = list(csv.DictReader(io.StringIO(manager.to_csv_str())))

    def reject_constant(value: str) -> None:
        pytest.fail(f"Invalid JSON constant: {value}")

    assert [
        json.loads(row["value"], parse_constant=reject_constant)
        if row["value"]
        else None
        for row in rows
    ] == [
        [{"key": "outer", "value": expected}],
        [],
        None,
        [{"key": "outer", "value": None}],
    ]
    assert manager.collect().equals(source)


@pytest.mark.requires("polars", "pyarrow")
@pytest.mark.parametrize("name", ["^value$", "*", ""])
@pytest.mark.parametrize("fallback", [False, True])
def test_map_csv_literal_names(name: str, fallback: bool) -> None:
    import polars as pl
    import pyarrow as pa

    if not hasattr(pl, "Map"):
        pytest.skip("Map dtype requires Polars 2")
    value_type = pa.struct(
        {
            name: pa.map_(pa.int64(), pa.int64()),
            "other": pa.binary() if fallback else pa.string(),
        }
    )
    source = pl.from_arrow(
        pa.table(
            {
                name: pa.array(
                    [
                        [
                            (
                                "outer",
                                {
                                    name: [(42, 1), (42, 2)],
                                    "other": b"abc" if fallback else "abc",
                                },
                            )
                        ],
                        [],
                        None,
                        [("outer", None)],
                    ],
                    type=pa.map_(pa.string(), value_type),
                ),
                "id": [0, 1, 2, 3],
            }
        )
    )
    source = source.rename({source.columns[0]: name})
    manager = PolarsTableManagerFactory.create()(source)
    rows = list(csv.DictReader(io.StringIO(manager.to_csv_str())))
    assert [json.loads(row[name]) if row[name] else None for row in rows] == [
        [
            {
                "key": "outer",
                "value": {
                    name: [{"key": 42, "value": 1}, {"key": 42, "value": 2}],
                    "other": "abc",
                },
            }
        ],
        [],
        None,
        [{"key": "outer", "value": None}],
    ]
    assert [row["id"] for row in rows] == ["0", "1", "2", "3"]
    assert manager.collect().equals(source)


@pytest.mark.requires("polars", "pyarrow")
@pytest.mark.parametrize("root", ["struct", "list", "array"])
@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize("lazy", [False, True])
def test_map_csv_root_containers(
    root: str, fallback: bool, lazy: bool
) -> None:
    import polars as pl
    import pyarrow as pa

    if not hasattr(pl, "Map"):
        pytest.skip("Map dtype requires Polars 2")
    map_type = pa.map_(pa.int64(), pa.binary() if fallback else pa.int64())
    entries = [
        (42, b"abc" if fallback else 1),
        (42, b"def" if fallback else 2),
    ]
    expected_entries = [
        {"key": 42, "value": "abc" if fallback else 1},
        {"key": 42, "value": "def" if fallback else 2},
    ]
    values: list[object]
    expected: list[object]
    if root == "struct":
        dtype = pa.struct({"^inner$": map_type, "other": pa.string()})
        values = [
            {"^inner$": entries, "other": "abc"},
            {"^inner$": [], "other": None},
            None,
        ]
        expected = [
            {"^inner$": expected_entries, "other": "abc"},
            {"^inner$": [], "other": None},
            None,
        ]
    elif root == "list":
        dtype = pa.list_(map_type)
        values = [[entries, [], None], [], None]
        expected = [[expected_entries, [], None], [], None]
    else:
        dtype = pa.list_(map_type, 3)
        values = [[entries, [], None], [[], None, []], None]
        expected = [[expected_entries, [], None], [[], None, []], None]
    source = pl.from_arrow(
        pa.table({"^value$": pa.array(values, type=dtype), "id": [0, 1, 2]})
    )
    manager = PolarsTableManagerFactory.create()(
        source.lazy() if lazy else source
    )
    rows = list(csv.DictReader(io.StringIO(manager.to_csv_str())))
    assert [
        json.loads(row["^value$"]) if row["^value$"] else None for row in rows
    ] == expected
    assert [row["id"] for row in rows] == ["0", "1", "2"]
    assert manager.collect().equals(source)


@pytest.mark.requires("polars", "pyarrow")
@pytest.mark.parametrize(
    "temporal", ["datetime", "datetime_tz", "duration", "time"]
)
@pytest.mark.parametrize("fallback", [False, True])
def test_map_csv_nanosecond_precision(temporal: str, fallback: bool) -> None:
    import polars as pl
    import pyarrow as pa

    if not hasattr(pl, "Map"):
        pytest.skip("Map dtype requires Polars 2")
    if temporal == "datetime":
        dtype = pa.timestamp("ns")
        expected = [
            "1970-01-01T00:00:00.000000001",
            "1970-01-01T00:00:00.000000002",
        ]
    elif temporal == "datetime_tz":
        dtype = pa.timestamp("ns", tz="America/New_York")
        expected = [
            "1969-12-31T19:00:00.000000001-05:00",
            "1969-12-31T19:00:00.000000002-05:00",
        ]
    elif temporal == "duration":
        dtype = pa.duration("ns")
        expected = ["-PT0.000000001S", "-PT0.000000002S"]
    else:
        dtype = pa.time64("ns")
        expected = ["00:00:00.000000001", "00:00:00.000000002"]
    value_type = (
        pa.struct({"temporal": pa.list_(dtype), "binary": pa.binary()})
        if fallback
        else dtype
    )
    ticks = [-1, -2] if temporal == "duration" else [1, 2]
    values = (
        [{"temporal": [*ticks, None], "binary": b"abc"}] * 2
        if fallback
        else ticks
    )
    source = pl.from_arrow(
        pa.table(
            {
                "value": pa.array(
                    [[(ticks[0], values[0]), (ticks[1], values[1])], [], None],
                    type=pa.map_(dtype, value_type),
                ),
                "id": [0, 1, 2],
            }
        )
    )
    manager = PolarsTableManagerFactory.create()(source)
    rows = list(csv.DictReader(io.StringIO(manager.to_csv_str())))
    expected_values = (
        [{"temporal": [*expected, None], "binary": "abc"}] * 2
        if fallback
        else expected
    )
    assert [
        json.loads(row["value"]) if row["value"] else None for row in rows
    ] == [
        [
            {"key": key, "value": value}
            for key, value in zip(expected, expected_values, strict=True)
        ],
        [],
        None,
    ]
    assert manager.collect().equals(source)


def assert_frame_equal(a: Any, b: Any) -> bool:
    import polars.testing

    if isinstance(a, nw.DataFrame):
        a = a.to_native()
    if isinstance(b, nw.DataFrame):
        b = b.to_native()
    polars.testing.assert_frame_equal(a, b)
    return True


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
class TestPolarsTableManagerFactory(unittest.TestCase):
    def get_complex_data(self) -> TableManager[Any]:
        import polars as pl

        complex_data = pl.DataFrame(
            {
                "strings": ["a", "b", "c"],
                "bool": [True, False, True],
                "int": [1, 2, 3],
                "large_int": [2**64, 2**65 + 1, 2**66 + 2],
                "float": [1.0, 2.0, 3.0],
                "decimals": [
                    decimal.Decimal("1.23"),
                    decimal.Decimal("4.56"),
                    decimal.Decimal("7.89"),
                ],
                "datetime": [
                    datetime.datetime(2021, 1, 1),
                    datetime.datetime(2021, 1, 2),
                    datetime.datetime(2021, 1, 3),
                ],
                "date": [
                    datetime.date(2021, 1, 1),
                    datetime.date(2021, 1, 2),
                    datetime.date(2021, 1, 3),
                ],
                "struct": [
                    {"a": 1, "b": 2},
                    {"a": 3, "b": 4},
                    {"a": 5, "b": 6},
                ],
                "list": pl.Series(
                    [[1, 2], [3, 4], [5, 6]], dtype=pl.List(pl.Int64)
                ),
                "nested_lists": pl.Series(
                    [[[1, 2]], [[3, 4]], [[5, 6]]],
                    dtype=pl.List(pl.List(pl.Int64)),
                ),
                "nested_arrays": pl.Series(
                    [[[1, 2]], [[3, 4]], [[5, 6]]],
                    dtype=pl.Array(pl.Array(pl.Int64, shape=(2,)), shape=(1,)),
                ),
                "array": pl.Series(
                    [[1], [2], [3]], dtype=pl.Array(pl.Int64, 1)
                ),
                "nulls": pl.Series([None, "data", None]),
                "category": pl.Series(
                    ["cat", "dog", "mouse"], dtype=pl.Categorical
                ),
                "set": [{1, 2}, {3, 4}, {5, 6}],
                "imaginary": [1 + 2j, 3 + 4j, 5 + 6j],
                "time": [
                    datetime.time(12, 30),
                    datetime.time(13, 45),
                    datetime.time(14, 15),
                ],
                "duration": [
                    datetime.timedelta(days=1),
                    datetime.timedelta(microseconds=315),
                    datetime.timedelta(hours=2, minutes=30),
                ],
                "nans": [float("nan"), -float("nan"), float("nan") + 1],
                "infs": [float("inf"), -float("inf"), float("inf") + 1],
                "mixed_list": [
                    [1, "two"],
                    [3.0, False],
                    [None, datetime.datetime(2021, 1, 1)],
                ],
                "structs_with_list": pl.Series(
                    "mixed",
                    [{"a": [1, 2], "b": 2}, {"a": [3, 4], "b": 4}, [5, 6]],
                    strict=False,
                ),
                "list_with_structs": pl.Series(
                    "list_with_structs",
                    [
                        [{"a": 1}, {"c": 3}],
                        [{"e": 5}],
                        [],
                    ],
                    strict=False,
                ),
                "enum_list": pl.Series(
                    [["A", "B", "C"], ["A", "B", "C"], ["A", "B", "C"]],
                    dtype=pl.List(pl.Enum(categories=["A", "B", "C"])),
                ),
                "binary": pl.Series(
                    [
                        b"\x00\x00\x00\x00\x01\xc0U\xe8\xb1n1\xc0T@D\xf1?Bc\x95\x83",
                        b"world",
                        b"foo",
                    ],
                    dtype=pl.Binary,
                ),
            },
            strict=False,
        )

        return self.factory.create()(complex_data)

    def setUp(self) -> None:
        import polars as pl

        self.factory = PolarsTableManagerFactory()
        self.data = pl.DataFrame(
            {
                # Integer
                "A": [1, 2, 3],
                # String
                "B": ["a", "b", "c"],
                # Float
                "C": [1.0, 2.0, 3.0],
                # Boolean
                "D": [True, False, True],
                # DateTime
                "E": [
                    datetime.datetime(2021, 1, 1),
                    datetime.datetime(2021, 1, 2),
                    datetime.datetime(2021, 1, 3),
                ],
            }
        )
        self.manager = self.factory.create()(self.data)

    def test_package_name(self) -> None:
        assert self.factory.package_name() == "polars"

    def test_to_csv(self) -> None:
        assert isinstance(self.manager.to_csv(), bytes)

    @pytest.mark.skipif(
        is_windows(),
        reason="Windows doesn't show microseconds unicode properly",
    )
    def test_to_csv_complex(self) -> None:
        complex_data = self.get_complex_data()
        # CSV does not support nested data types and binary data
        columns = [
            col
            for col in complex_data.get_column_names()
            if col
            not in [
                "nested_lists",
                "nested_arrays",
                "list_with_structs",
                "structs_with_list",
                "binary",
            ]
        ]
        manager = complex_data.select_columns(columns)
        data = manager.to_csv()
        assert isinstance(data, bytes)
        snapshot("polars.csv", data.decode("utf-8"))

    def test_to_csv_array(self) -> None:
        import numpy as np
        import polars as pl

        df = pl.DataFrame(
            {"a": [np.arange(5) for _ in range(10)]},
            schema={"a": pl.Array(pl.Int64, 5)},
        )
        manager = self.factory.create()(df)
        assert isinstance(manager.to_csv(), bytes)

    def test_to_parquet(self) -> None:
        assert isinstance(self.manager.to_parquet(), bytes)

    def test_to_json(self) -> None:
        assert isinstance(self.manager.to_json(), bytes)

    def test_to_json_apply_format_mapping(self) -> None:
        import polars as pl

        format_mapping: FormatMapping = {
            "A": lambda x: x * 2,
        }
        json_bytes = self.manager.to_json(format_mapping)
        assert isinstance(json_bytes, bytes)

        formatted_data = pl.read_json(json_bytes)
        assert formatted_data["A"].to_list() == [2, 4, 6]

    @pytest.mark.skipif(
        is_windows(),
        reason="Windows doesn't show microseconds unicode properly",
    )
    def test_to_json_complex(self) -> None:
        complex_data = self.get_complex_data()
        data = complex_data.to_json()
        assert isinstance(data, bytes)
        snapshot("polars.json", data.decode("utf-8"))

        json_data = json.loads(data)
        assert json_data[0]["duration"] == "1d"
        assert json_data[1]["duration"] == "315µs"
        assert json_data[2]["duration"] == "2h 30m"

        # Check nans and infs
        assert math.isnan(json_data[0]["nans"])
        assert math.isnan(json_data[1]["nans"])
        assert math.isnan(json_data[2]["nans"])
        assert json_data[0]["infs"] == "inf"
        assert json_data[1]["infs"] == "-inf"
        assert json_data[2]["infs"] == "inf"

    def test_complex_data_field_types(self) -> None:
        complex_data = self.get_complex_data()
        field_types = complex_data.get_field_types()
        snapshot("polars.field_types.json", json.dumps(field_types))

    def test_select_rows(self) -> None:
        indices = [0, 2]
        selected_manager = self.manager.select_rows(indices)
        assert "PolarsTableManager" in str(type(selected_manager))
        expected_data = self.data[indices]
        assert assert_frame_equal(selected_manager.data, expected_data)

    def test_select_rows_empty(self) -> None:
        selected_manager = self.manager.select_rows([])
        assert selected_manager.data.shape == (0, 5)
        assert selected_manager.data.columns == ["A", "B", "C", "D", "E"]

    def test_select_columns(self) -> None:
        columns = ["A"]
        selected_manager = self.manager.select_columns(columns)
        assert "PolarsTableManager" in str(type(selected_manager))
        expected_data = self.data.select(columns)
        assert assert_frame_equal(selected_manager.data, expected_data)

    def test_drop_columns(self) -> None:
        columns = ["A"]
        dropped_manager = self.manager.drop_columns(columns)
        expected_data = self.data.drop(columns)
        assert assert_frame_equal(dropped_manager.data, expected_data)

    def test_get_row_headers(self) -> None:
        expected_headers = []
        assert self.manager.get_row_headers() == expected_headers

    def test_is_type(self) -> None:
        assert self.manager.is_type(self.data)
        assert not self.manager.is_type("not a dataframe")

    def test_get_field_types(self) -> None:
        import polars as pl

        expected_field_types = [
            ("A", ("integer", "i64")),
            ("B", ("string", "str")),
            ("C", ("number", "f64")),
            ("D", ("boolean", "bool")),
            ("E", ("datetime", "datetime[μs]")),
        ]
        assert self.manager.get_field_types() == expected_field_types

        complex_data = pl.DataFrame(
            {
                "A": [1, 2, 3],
                "B": ["a", "b", "c"],
                "C": [1.0, 2.0, 3.0],
                "D": [True, False, True],
                "E": [1 + 2j, 3 + 4j, 5 + 6j],
                "F": [None, None, None],
                "G": [{1, 2}, {3, 4}, {5, 6}],
                "H": [
                    datetime.datetime(2021, 1, 1),
                    datetime.datetime(2021, 1, 2),
                    datetime.datetime(2021, 1, 3),
                ],
                "I": [
                    "1 days",
                    "2 days",
                    "3 days",
                ],
                "J": [
                    "0-5",
                    "5-10",
                    "10-15",
                ],
                "K": [
                    datetime.date(2021, 1, 1),
                    datetime.date(2021, 1, 2),
                    datetime.date(2021, 1, 3),
                ],
                "L": [
                    datetime.time(1, 2, 3),
                    datetime.time(4, 5, 6),
                    datetime.time(7, 8, 9),
                ],
            }
        )
        expected_field_types = [
            ("A", ("integer", "i64")),
            ("B", ("string", "str")),
            ("C", ("number", "f64")),
            ("D", ("boolean", "bool")),
            ("E", ("unknown", "object")),
            ("F", ("unknown", "null")),
            ("G", ("unknown", "object")),
            ("H", ("datetime", "datetime[μs]")),
            ("I", ("string", "str")),
            ("J", ("string", "str")),
            ("K", ("date", "date")),
            ("L", ("time", "time")),
        ]
        assert (
            self.factory.create()(complex_data).get_field_types()
            == expected_field_types
        )

    def test_limit(self) -> None:
        limited_manager = self.manager.take(1, 0)
        expected_data = self.data.head(1)
        assert "PolarsTableManager" in str(type(limited_manager))
        assert assert_frame_equal(limited_manager.data, expected_data)

    def test_take(self) -> None:
        assert self.manager.take(1, 0).data["A"].to_list() == [1]
        assert self.manager.take(2, 0).data["A"].to_list() == [1, 2]
        assert self.manager.take(2, 1).data["A"].to_list() == [2, 3]
        assert self.manager.take(2, 2).data["A"].to_list() == [3]

    def test_take_zero(self) -> None:
        limited_manager = self.manager.take(0, 0)
        assert limited_manager.data.is_empty()

    def test_take_negative(self) -> None:
        with pytest.raises(ValueError):
            self.manager.take(-1, 0)

    def test_take_negative_offset(self) -> None:
        with pytest.raises(ValueError):
            self.manager.take(1, -1)

    def test_take_out_of_bounds(self) -> None:
        # Too large of page
        assert len(self.manager.take(10, 0).data) == 3
        assert len(self.data) == 3

        # Too large of page and offset
        assert self.manager.take(10, 10).data.is_empty()

    def test_stats_integer(self) -> None:
        column = "A"
        stats = self.manager.get_stats(column)
        assert stats == ColumnStats(
            total=3,
            nulls=0,
            unique=3,
            min=1,
            max=3,
            mean=2.0,
            median=2.0,
            std=1.0,
            p5=1.0,
            p25=2.0,
            p75=3.0,
            p95=3.0,
        )

    def test_stats_string(self) -> None:
        column = "B"
        stats = self.manager.get_stats(column)
        assert stats == ColumnStats(
            total=3,
            nulls=0,
            unique=3,
        )

    def test_stats_number(self) -> None:
        column = "C"
        stats = self.manager.get_stats(column)
        assert stats == ColumnStats(
            total=3,
            nulls=0,
            min=1.0,
            max=3.0,
            mean=2.0,
            median=2.0,
            std=1.0,
            unique=3,
            p5=1.0,
            p25=2.0,
            p75=3.0,
            p95=3.0,
        )

    def test_stats_boolean(self) -> None:
        column = "D"
        stats = self.manager.get_stats(column)
        assert stats == ColumnStats(
            total=3,
            nulls=0,
            true=2,
            false=1,
        )

    def test_stats_datetime(self) -> None:
        column = "E"
        stats = self.manager.get_stats(column)
        assert stats == ColumnStats(
            total=3,
            nulls=0,
            min=datetime.datetime(2021, 1, 1, 0, 0),
            max=datetime.datetime(2021, 1, 3, 0, 0),
            mean=datetime.datetime(2021, 1, 2, 0, 0),
            median=datetime.datetime(2021, 1, 2, 0, 0),
            p5=datetime.datetime(2021, 1, 1, 0, 0),
            p25=datetime.datetime(2021, 1, 2, 0, 0),
            p75=datetime.datetime(2021, 1, 3, 0, 0),
            p95=datetime.datetime(2021, 1, 3, 0, 0),
        )

    def test_stats_date(self) -> None:
        import polars as pl

        data = pl.DataFrame(
            {
                "A": [datetime.date(2021, 1, 1), datetime.date(2021, 1, 2)],
            }
        )
        manager = self.factory.create()(data)
        stats = manager.get_stats("A")
        assert stats == ColumnStats(
            total=2,
            nulls=0,
            min=datetime.date(2021, 1, 1),
            max=datetime.date(2021, 1, 2),
            mean=datetime.datetime(2021, 1, 1, 12, 0),
            # TODO: narwhals doesn't support median
            # and polars doesn't support quantiles for dates
            # median=datetime.datetime(2021, 1, 1, 12, 0),
        )

    def test_stats_does_fail_on_each_column(self) -> None:
        complex_data = self.get_complex_data()
        for column in complex_data.get_column_names():
            assert complex_data.get_stats(column) is not None

    def test_sort_values(self) -> None:
        sorted_df = self.manager.sort_values(
            [SortArgs(by="A", descending=True)]
        ).data
        expected_df = self.data.sort("A", descending=True)
        assert assert_frame_equal(sorted_df, expected_df)

    def test_get_unique_column_values(self) -> None:
        column = "A"
        unique_values = self.manager.get_unique_column_values(column)
        assert unique_values == [1, 2, 3]

    def test_get_sample_values(self) -> None:
        sample_values = self.manager.get_sample_values("A")
        assert sample_values == [1, 2, 3]
        sample_values = self.manager.get_sample_values("B")
        assert sample_values == ["a", "b", "c"]

    def test_search(self) -> None:
        import polars as pl

        df = pl.DataFrame(
            {
                "A": [1, 2, 3],
                "B": ["foo", "bar", "baz"],
                "C": [True, False, True],
                "D": [["zz", "yyy"], [], []],
                "E": [1.1, 2.2, 3.3],
                "F": [
                    datetime.timedelta(days=1),
                    datetime.timedelta(hours=2, minutes=30),
                    None,
                ],
                "G": ["U", "T", "V"],
            }
        )
        manager = self.factory.create()(df)
        # Exact match
        assert manager.search("foo").get_num_rows() == 1
        # Contains
        assert manager.search("a").get_num_rows() == 2
        # Case insensitive
        assert manager.search("v").get_num_rows() == 1
        assert manager.search("V").get_num_rows() == 1
        # Case insensitive / boolean
        assert manager.search("true").get_num_rows() == 2
        # Overmatch
        assert manager.search("food").get_num_rows() == 0
        # Int (exact match)
        assert manager.search("1").get_num_rows() == 1
        # Float (exact match)
        assert manager.search("1.1").get_num_rows() == 1
        # List (exact match)
        assert manager.search("yyy").get_num_rows() == 1
        assert manager.search("y").get_num_rows() == 0
        # Match durations as displayed in the table
        assert manager.search("1d").get_num_rows() == 1
        assert manager.search("2H 30m").get_num_rows() == 1

    def test_apply_formatting_does_not_modify_original_data(self) -> None:
        original_data = self.data.clone()
        format_mapping = {
            "A": lambda x: x * 2,
            "B": lambda x: x.upper(),
        }
        assert self.manager.apply_formatting(format_mapping).data is not None
        assert_frame_equal(self.manager.data, original_data)

    def test_apply_formatting(self) -> None:
        import polars as pl

        format_mapping: FormatMapping = {
            "A": lambda x: x * 2,
            "B": lambda x: x.upper(),
            "C": lambda x: f"{x:.2f}",
            "D": lambda x: not x,
            "E": lambda x: x.strftime("%Y-%m-%d"),
        }

        formatted_data = self.manager.apply_formatting(format_mapping).data
        expected_data = pl.DataFrame(
            {
                "A": [2, 4, 6],
                "B": ["A", "B", "C"],
                "C": ["1.00", "2.00", "3.00"],
                "D": [False, True, False],
                "E": ["2021-01-01", "2021-01-02", "2021-01-03"],
            }
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_apply_formatting_with_empty_dataframe(self) -> None:
        import polars as pl

        empty_data = pl.DataFrame({"A": []})
        manager = self.factory.create()(empty_data)

        format_mapping: FormatMapping = {
            "A": lambda x: x * 2,
        }

        formatted_data = manager.apply_formatting(format_mapping).data
        assert_frame_equal(formatted_data, empty_data)

    def test_apply_formatting_partial(self) -> None:
        import polars as pl

        format_mapping: FormatMapping = {
            "A": lambda x: x * 2,
        }

        formatted_data = self.manager.apply_formatting(format_mapping).data
        expected_data = pl.DataFrame(
            {
                "A": [2, 4, 6],
                "B": ["a", "b", "c"],
                "C": [1.0, 2.0, 3.0],
                "D": [True, False, True],
                "E": [
                    datetime.datetime(2021, 1, 1),
                    datetime.datetime(2021, 1, 2),
                    datetime.datetime(2021, 1, 3),
                ],
            }
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_apply_formatting_empty(self) -> None:
        format_mapping: FormatMapping = {}

        formatted_data = self.manager.apply_formatting(format_mapping).data
        assert_frame_equal(formatted_data, self.data)

    def test_apply_formatting_invalid_column(self) -> None:
        format_mapping: FormatMapping = {
            "Z": lambda x: x * 2,
        }

        formatted_data = self.manager.apply_formatting(format_mapping).data
        assert_frame_equal(formatted_data, self.data)

    def test_apply_formatting_with_nan(self) -> None:
        import polars as pl

        data_with_nan = self.data.clone()
        data_with_nan = data_with_nan.with_columns(
            pl.when(pl.col("A").is_not_null())
            .then(pl.col("A"))
            .otherwise(None)
            .alias("A")
        )
        manager_with_nan = self.factory.create()(data_with_nan)

        format_mapping: FormatMapping = {
            "A": lambda x: x * 2 if x is not None else x,
        }

        formatted_data = manager_with_nan.apply_formatting(format_mapping).data
        expected_data = data_with_nan.clone()
        expected_data = expected_data.with_columns(
            pl.when(pl.col("A").is_not_null())
            .then(pl.col("A") * 2)
            .otherwise(None)
            .alias("A")
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_apply_formatting_with_multi_index(self) -> None:
        import polars as pl

        data = pl.DataFrame(
            {
                "A": [1, 2, 3],
                "B": ["a", "b", "c"],
            }
        ).with_row_index()
        data = data.with_columns(pl.col("index").cast(pl.Utf8))

        manager = self.factory.create()(data)

        format_mapping: FormatMapping = {
            "A": lambda x: x * 2,
            "B": lambda x: x.upper(),
        }

        formatted_data = manager.apply_formatting(format_mapping).data
        expected_data = pl.DataFrame(
            {
                "index": ["0", "1", "2"],
                "A": [2, 4, 6],
                "B": ["A", "B", "C"],
            }
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_apply_formatting_with_categorical_data(self) -> None:
        import polars as pl

        data = pl.DataFrame(
            {
                "A": pl.Series(["a", "b", "a"]).cast(pl.Categorical),
                "B": [1, 2, 3],
            }
        )
        manager = self.factory.create()(data)

        format_mapping: FormatMapping = {
            "A": lambda x: x.upper(),
            "B": lambda x: x * 2,
        }

        formatted_data = manager.apply_formatting(format_mapping).data
        expected_data = pl.DataFrame(
            {
                "A": pl.Series(["A", "B", "A"]),
                "B": [2, 4, 6],
            }
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_apply_formatting_with_datetime_index(self) -> None:
        import polars as pl

        data = pl.DataFrame(
            {
                "A": [1, 2, 3],
                "B": ["a", "b", "c"],
            }
        ).with_columns(
            pl.date_range(
                start=datetime.datetime(2021, 1, 1),
                end=datetime.datetime(2021, 1, 3),
                interval="1d",
            ).alias("index")
        )
        data = data.with_columns(pl.col("index").cast(pl.Utf8))

        manager = self.factory.create()(data)

        format_mapping: FormatMapping = {
            "A": lambda x: x * 2,
            "B": lambda x: x.upper(),
        }

        formatted_data = manager.apply_formatting(format_mapping).data
        expected_data = pl.DataFrame(
            {
                "A": [2, 4, 6],
                "B": ["A", "B", "C"],
                "index": ["2021-01-01", "2021-01-02", "2021-01-03"],
            }
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_apply_formatting_with_complex_data(self) -> None:
        import polars as pl

        data = pl.DataFrame(
            {
                "A": [1, 2, 3],
                "B": ["a", "b", "c"],
                "C": [1.0, 2.0, 3.0],
                "D": [True, False, True],
                "E": [
                    datetime.datetime(2021, 1, 1),
                    datetime.datetime(2021, 1, 2),
                    datetime.datetime(2021, 1, 3),
                ],
                "F": [[1, 2, 3], [4, 5, 6], [7, 8, 9]],
                "G": [1 + 2j, 3 + 4j, 5 + 6j],
            }
        )
        manager = self.factory.create()(data)

        format_mapping: FormatMapping = {
            "A": lambda x: x * 2,
            "B": lambda x: x.upper(),
            "C": lambda x: f"{x:.2f}",
            "D": lambda x: not x,
            "E": lambda x: x.strftime("%Y-%m-%d"),
            "G": abs,
        }

        formatted_data = manager.apply_formatting(format_mapping).data
        expected_data = pl.DataFrame(
            {
                "A": [2, 4, 6],
                "B": ["A", "B", "C"],
                "C": ["1.00", "2.00", "3.00"],
                "D": [False, True, False],
                "E": ["2021-01-01", "2021-01-02", "2021-01-03"],
                "F": [
                    [1, 2, 3],
                    [4, 5, 6],
                    [7, 8, 9],
                ],  # No formatting applied
                "G": [2.23606797749979, 5.0, 7.810249675906654],
            }
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_apply_formatting_with_none_values(self) -> None:
        import polars as pl

        # Create test data with None values in different types of columns
        data = pl.DataFrame(
            {
                "strings": ["a", None, "c"],
                "integers": [1, None, 3],
                "floats": [1.5, None, 3.5],
                "booleans": [True, None, False],
                "dates": [
                    datetime.date(2021, 1, 1),
                    None,
                    datetime.date(2021, 1, 3),
                ],
                "lists": [[1, 2], None, [5, 6]],
            },
        )
        manager = self.factory.create()(data)

        format_mapping: FormatMapping = {
            "strings": lambda x: "MISSING" if x is None else x.upper(),
            "integers": lambda x: -100 if x is None else x * 2,
            "floats": lambda x: "---" if x is None else f"{x:.1f}",
            "booleans": lambda x: "MISSING" if x is None else str(x).upper(),
            "dates": lambda x: (
                "No Date" if x is None else x.strftime("%Y-%m-%d")
            ),
            "lists": lambda x: "Empty" if x is None else f"List({len(x)})",
        }

        formatted_data = manager.apply_formatting(format_mapping).data
        expected_data = pl.DataFrame(
            {
                "strings": ["A", "MISSING", "C"],
                "integers": [2, -100, 6],
                "floats": ["1.5", "---", "3.5"],
                "booleans": ["TRUE", "MISSING", "FALSE"],
                "dates": ["2021-01-01", "No Date", "2021-01-03"],
                "lists": ["List(2)", "Empty", "List(2)"],
            }
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_empty_dataframe(self) -> None:
        import polars as pl

        empty_df = pl.DataFrame()
        empty_manager = self.factory.create()(empty_df)
        assert empty_manager.get_num_rows() == 0
        assert empty_manager.get_num_columns() == 0
        assert empty_manager.get_column_names() == []
        assert empty_manager.get_field_types() == []

    def test_dataframe_with_all_null_column(self) -> None:
        import polars as pl

        df = pl.DataFrame({"A": [1, 2, 3], "B": [None, None, None]})
        manager = self.factory.create()(df)
        stats = manager.get_stats("B")
        assert stats.nulls == 3
        assert stats.total == 3

    def test_dataframe_with_mixed_types(self) -> None:
        import polars as pl

        df = pl.DataFrame({"A": [1, "two", 3.0, True]}, strict=False)
        manager = self.factory.create()(df)
        assert manager.get_field_type("A") == ("string", "str")

    def test_search_treats_query_as_literal(self) -> None:
        import polars as pl

        df = pl.DataFrame(
            {
                "A": [
                    "apple",
                    "banana",
                    "C++",
                    "c++ guide",
                    "ΟΣ",
                    "ος",
                    "οσ",
                    "İstanbul",
                ]
            }
        )
        manager = self.factory.create()(df)
        assert manager.search("^[ab]").get_num_rows() == 0
        assert manager.search("c++").get_num_rows() == 2
        assert manager.search("C++ G").get_num_rows() == 1
        assert manager.search("a.b").get_num_rows() == 0
        assert manager.search("Σ").get_num_rows() == 3
        assert manager.search("İ").get_num_rows() == 1

    def test_search_wide_dataframe(self) -> None:
        """Regression test: search must not crash on wide tables (GitHub #8449)."""
        import polars as pl

        num_cols = 5000
        data = {f"col_{i}": ["a", "b", "c"] for i in range(num_cols)}
        data["col_0"] = ["target", "b", "c"]
        df = pl.DataFrame(data)
        manager = self.factory.create()(df)

        result = manager.search("target")
        assert result.get_num_rows() == 1

        result = manager.search("b")
        assert result.get_num_rows() == 1

        result = manager.search("nonexistent")
        assert result.get_num_rows() == 0

    def test_sort_values_with_nulls(self) -> None:
        import polars as pl

        df = pl.DataFrame({"A": [3, 1, None, 2]})
        manager = self.factory.create()(df)
        sorted_manager = manager.sort_values(
            [SortArgs(by="A", descending=True)]
        )
        assert sorted_manager.data["A"].to_list()[:-1] == [
            3.0,
            2.0,
            1.0,
        ]
        last = sorted_manager.data["A"][-1]
        assert last is None or isnan(last)

        # ascending
        sorted_manager = manager.sort_values(
            [SortArgs(by="A", descending=False)]
        )
        assert sorted_manager.data["A"].to_list()[:-1] == [
            1.0,
            2.0,
            3.0,
        ]
        last = sorted_manager.data["A"][-1]
        assert last is None or isnan(last)

    def test_get_field_types_with_datetime(self):
        import polars as pl

        data = pl.DataFrame(
            {
                "date_col": [
                    datetime.date(2021, 1, 1),
                    datetime.date(2021, 1, 3),
                ],
                "datetime_col": [
                    datetime.datetime(2021, 1, 1),
                    datetime.datetime(2021, 1, 3),
                ],
                "time_col": [
                    datetime.time(1, 2, 3),
                    datetime.time(4, 5, 6),
                ],
            }
        )
        manager = self.factory.create()(data)

        assert manager.get_field_type("date_col") == ("date", "date")
        assert manager.get_field_type("datetime_col") == (
            "datetime",
            "datetime[μs]",
        )
        assert manager.get_field_type("time_col") == ("time", "time")

    @pytest.mark.skipif(
        not DependencyManager.pillow.has(), reason="pillow not installed"
    )
    def test_get_field_types_with_pil_images(self):
        import numpy as np
        import polars as pl
        from PIL import Image

        # Create a simple image
        img_array = np.zeros((10, 10, 3), dtype=np.uint8)
        img = Image.fromarray(img_array)

        # Create a dataframe with an image column
        data = pl.DataFrame(
            {"image_col": [img, img, img], "text_col": ["a", "b", "c"]}
        )

        manager = self.factory.create()(data)

        # PIL images should be treated as objects
        assert manager.get_field_type("image_col") == ("unknown", "object")
        assert manager.get_field_type("text_col") == ("string", "str")

        as_json = manager.to_json_str()
        assert "data:image/png" in as_json

    def test_lazy_frame(self):
        import warnings

        import polars as pl

        with warnings.catch_warnings(record=True) as recorded_warnings:
            df = pl.LazyFrame(
                {
                    "A": range(100000),
                    "B": range(100000),
                }
            )
            manager = self.factory.create()(df)
            assert manager.get_num_columns() == 2
            assert manager.get_num_rows(force=False) is None
            assert manager.get_num_rows(force=True) == 100000
            assert manager.get_field_types() == [
                ("A", ("integer", "i64")),
                ("B", ("integer", "i64")),
            ]
            assert manager.take(count=10, offset=0).get_num_rows() == 10

            result = manager.take(count=5, offset=10)
            assert result.get_num_rows() == 5
            assert result.data.collect()["A"].to_list() == [10, 11, 12, 13, 14]

        assert len(recorded_warnings) == 0

    def test_to_json_bigint(self) -> None:
        import polars as pl

        data = pl.DataFrame(
            {
                "A": [
                    20,
                    9007199254740992,
                ],  # MAX_SAFE_INTEGER and MAX_SAFE_INTEGER + 1
                "B": [
                    -20,
                    -9007199254740992,
                ],  # MIN_SAFE_INTEGER and MIN_SAFE_INTEGER - 1
            }
        )
        manager = self.factory.create()(data)
        json_data = json.loads(manager.to_json())

        # Regular integers should remain as numbers
        assert json_data[0]["A"] == 20
        assert json_data[0]["B"] == -20

        # Large integers should be converted to objects
        assert json_data[1]["A"] == {BIGINT_KEY: "9007199254740992"}
        assert json_data[1]["B"] == {BIGINT_KEY: "-9007199254740992"}

    @pytest.mark.xfail(
        reason="Polars does not support writing binary data to JSON"
    )
    def test_to_json_binary(self) -> None:
        # Remove casting to string once binary is supported
        import polars as pl

        data = pl.DataFrame(
            {
                "A": [
                    b"\x00\x00\x00\x00\x01\xc0U\xe8\xb1n1\xc0T@D\xf1?Bc\x95\x83"
                ]
            }
        )

        data.write_json()

    def test_to_json_enum_list_supported(self) -> None:
        import polars as pl

        data = {"A": [["A", "B", "C"], ["A", "B", "C"], ["A", "B", "C"]]}

        data_enum = pl.DataFrame(
            data, schema={"A": pl.List(pl.Enum(categories=["A", "B", "C"]))}
        )
        data_enum.write_json()

        data_list = pl.DataFrame(data, schema={"A": pl.List(pl.Categorical())})
        data_list.write_json()

    @pytest.mark.xfail(
        reason="Polars does not properly order sliced data to json when enums in list"
    )
    def test_failing_enums_list(self) -> None:
        import polars as pl

        class MyEnum(Enum):
            A = 1
            B = 2
            C = 3
            D = 4

        # Create 10 rows cycling through enum values B, C, D, A...
        enum_names = [e.name for e in MyEnum]
        rows = [
            {"value": [enum_names[i % len(enum_names)]]} for i in range(1, 11)
        ]

        expected_first_five = '[{"value":["B"]},{"value":["C"]},{"value":["D"]},{"value":["A"]},{"value":["B"]}]'
        expected_second_five = '[{"value":["C"]},{"value":["D"]},{"value":["A"]},{"value":["B"]},{"value":["C"]}]'

        # Test without schema - works fine
        df = pl.DataFrame(rows)
        assert df[0:5].write_json() == expected_first_five
        assert df[5:10].write_json() == expected_second_five

        # Test with schema - second slice fails
        schema = {"value": pl.List(pl.Enum(enum_names))}
        df_schema = pl.DataFrame(rows, schema=schema)
        assert df_schema[0:5].write_json() == expected_first_five
        assert df_schema[5:10].write_json() == expected_second_five  # fails

    def test_to_json_str_strict_json(self) -> None:
        import polars as pl

        data = pl.DataFrame({"A": [1, 2, 3]})
        manager = self.factory.create()(data)
        json_str = manager.to_json_str(strict_json=True)
        assert json_str == '[{"A":1},{"A":2},{"A":3}]'

    def test_to_json_str_strict_json_with_nans(self) -> None:
        import polars as pl

        data = pl.DataFrame(
            {"A": [1, 2, 3, float("nan"), float("inf")]}, strict=False
        )
        manager = self.factory.create()(data)
        json_str = manager.to_json_str(strict_json=True)
        assert (
            json_str == '[{"A":1.0},{"A":2.0},{"A":3.0},{"A":null},{"A":null}]'
        )

    def test_to_json_str_strict_json_with_complex_data(self) -> None:
        data = self.get_complex_data()
        json_str = data.to_json_str(strict_json=True)
        snapshot("polars.download.json", json_str)


@pytest.mark.requires("polars")
@pytest.mark.parametrize("lazy", [False, True])
@pytest.mark.parametrize(
    ("count", "offset"), [(0, 0), (0, 2), (2, 0), (2, 2), (2, 10)]
)
def test_take_filtered_sorted_page(
    lazy: bool, count: int, offset: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    import polars as pl

    source = pl.DataFrame(
        {"value": [6, 1, 5, 2, 4, 3], "label": list("abcdef")}
    ).with_row_index("_marimo_row_id")
    original = source.clone()
    frame = source.lazy() if lazy else source
    manager = PolarsTableManagerFactory.create()(frame)
    filtered = manager.with_new_data(
        manager.data.filter(nw.col("value") > 1)
    ).sort_values([SortArgs(by="value", descending=True)])
    expected = (
        source.filter(pl.col("value") > 1)
        .sort("value", descending=True)
        .slice(offset, count)
        .to_dicts()
    )
    collected_shapes: list[tuple[int, int]] = []
    collect = pl.LazyFrame.collect

    def record_collect(
        self: pl.LazyFrame, *args: Any, **kwargs: Any
    ) -> pl.DataFrame:
        result = collect(self, *args, **kwargs)
        collected_shapes.append(result.shape)
        return result

    monkeypatch.setattr(pl.LazyFrame, "collect", record_collect)
    page = filtered.take(count, offset)
    assert collected_shapes == []
    assert isinstance(nw.to_native(page.data), pl.LazyFrame) == lazy
    assert json.loads(page.to_json_str()) == expected
    if lazy:
        assert collected_shapes == [(len(expected), 3)]
    assert source.equals(original)


@pytest.mark.requires("polars")
@pytest.mark.parametrize("nested", [False, True])
def test_csv_decimal_comma_nested(nested: bool) -> None:
    import polars as pl

    data = {"amount": [3.1416]}
    frame = pl.DataFrame(data)
    if nested:
        frame = frame.with_columns(pl.Series("nested", [[1, 2]]))
    manager = PolarsTableManagerFactory.create()(frame)
    rows = list(
        csv.reader(io.StringIO(manager.to_csv_str(decimal_comma=True)))
    )
    assert rows[1][0] == "3,1416"


@pytest.mark.requires("polars")
@pytest.mark.parametrize("separator", [",", ";", "\t"])
@pytest.mark.parametrize("lazy", [False, True])
def test_csv_decimal_comma_old_polars(
    monkeypatch: pytest.MonkeyPatch, separator: str, lazy: bool
) -> None:
    import polars as pl

    original = pl.DataFrame.write_csv

    def write_csv(self: pl.DataFrame, *, separator: str = ",") -> str:
        return original(self, separator=separator)

    monkeypatch.setattr(pl.DataFrame, "write_csv", write_csv)
    PolarsTableManagerFactory.create.cache_clear()
    try:
        frame = pl.DataFrame(
            {
                "amount": [3.14],
                "list": [[1, 2]],
                "struct": [{"value": 1.5}],
                "count": [2],
                "text": ["1.5"],
            }
        )
        manager = PolarsTableManagerFactory.create()(
            frame.lazy() if lazy else frame
        )
        for decimal_comma in (False, True):
            output = manager.to_csv_str(
                separator=separator, decimal_comma=decimal_comma
            )
            assert list(
                csv.reader(io.StringIO(output), delimiter=separator)
            ) == [
                ["amount", "list", "struct", "count", "text"],
                [
                    "3,14" if decimal_comma else "3.14",
                    "1,2",
                    '{"value":1.5}',
                    "2",
                    "1.5",
                ],
            ]
    finally:
        PolarsTableManagerFactory.create.cache_clear()
