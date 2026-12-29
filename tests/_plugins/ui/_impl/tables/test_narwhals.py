from __future__ import annotations

import datetime
import json
import time
import unittest
from decimal import Decimal
from math import isnan, nextafter
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

import narwhals.stable.v2 as nw
import pytest

from marimo._data.models import BinValue, ColumnStats
from marimo._dependencies.dependencies import DependencyManager
from marimo._output.data.data import BIGINT_KEY
from marimo._plugins.ui._impl.input import button
from marimo._plugins.ui._impl.table import SortArgs
from marimo._plugins.ui._impl.tables.format import FormatMapping
from marimo._plugins.ui._impl.tables.narwhals_table import (
    NAN_VALUE,
    NEGATIVE_INF,
    POSITIVE_INF,
    NarwhalsTableManager,
)
from marimo._plugins.ui._impl.tables.table_manager import (
    TableCell,
    TableCoordinate,
    TableManager,
)
from marimo._plugins.ui._impl.tables.utils import get_table_manager
from marimo._utils.narwhals_utils import unwrap_py_scalar
from tests._data.mocks import (
    EAGER_LIBS,
    NON_EAGER_LIBS,
    DFType,
    create_dataframes,
)
from tests.mocks import snapshotter

if TYPE_CHECKING:
    from narwhals.stable.v2.typing import DataFrameT

HAS_DEPS = DependencyManager.polars.has()

snapshot = snapshotter(__file__)

SUPPORTED_LIBS: list[DFType] = [
    "pandas",
    "polars",
    "ibis",
    "lazy-polars",
    "pyarrow",
]


def assert_frame_equal(a: DataFrameT, b: DataFrameT) -> None:
    return a.to_dict(as_series=False) == b.to_dict(as_series=False)


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
class TestNarwhalsTableManagerFactory(unittest.TestCase):
    def get_complex_data(self) -> TableManager[Any]:
        import polars as pl

        complex_data = pl.DataFrame(
            {
                "strings": ["a", "b", "c"],
                "bool": [True, False, True],
                "int": [1, 2, 3],
                "float": [1.0, 2.0, 3.0],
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
                    datetime.timedelta(days=2),
                    datetime.timedelta(days=3),
                ],
                "mixed_list": [
                    [1, "two"],
                    [3.0, False],
                    [None, datetime.datetime(2021, 1, 1)],
                ],
            },
            strict=False,
        )

        return NarwhalsTableManager.from_dataframe(complex_data)

    def setUp(self) -> None:
        import polars as pl

        self.data = pl.DataFrame(
            {  # type: ignore
                # Integer
                "A": [1, 2, 3],
                # String
                "B": ["aaa", "b", "c"],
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
        self.manager = NarwhalsTableManager.from_dataframe(self.data)

    def test_to_csv(self) -> None:
        assert isinstance(self.manager.to_csv(), bytes)

        complex_data = self.get_complex_data()
        with pytest.raises(nw.exceptions.NarwhalsError):
            # Polars doesn't support writing nested lists to csv
            complex_data.to_csv()

    def test_to_csv_array(self) -> None:
        import numpy as np
        import polars as pl

        df = pl.DataFrame(
            {"a": [np.arange(5) for _ in range(10)]},
            schema={"a": pl.Array(pl.Int64, 5)},
        )
        manager = NarwhalsTableManager.from_dataframe(df)
        with pytest.raises(nw.exceptions.NarwhalsError):
            # Polars doesn't support writing nested lists to csv
            manager.to_csv()

    @pytest.mark.xfail(
        reason="Narwhals (polars) doesn't support writing nested lists to csv"
    )
    def test_to_csv_complex(self) -> None:
        complex_data = self.get_complex_data()
        data = complex_data.to_csv_str()
        assert isinstance(data, str)
        snapshot("narwhals.csv", data)

    def test_to_json(self) -> None:
        assert isinstance(self.manager.to_json(), bytes)

    def test_to_json_complex(self) -> None:
        complex_data = self.get_complex_data()
        data = complex_data.to_json_str()
        assert isinstance(data, str)
        snapshot("narwhals.json", data)

    def test_complex_data_field_types(self) -> None:
        complex_data = self.get_complex_data()
        field_types = complex_data.get_field_types()
        snapshot("narwhals.field_types.json", json.dumps(field_types))

    def test_select_rows(self) -> None:
        indices = [0, 2]
        selected_manager = self.manager.select_rows(indices)
        expected_data = self.data[indices]
        assert_frame_equal(selected_manager.data, expected_data)

    def test_select_rows_empty(self) -> None:
        selected_manager = self.manager.select_rows([])
        assert selected_manager.data.shape == (0, 5)
        assert selected_manager.data.columns == ["A", "B", "C", "D", "E"]

    def test_select_columns(self) -> None:
        columns = ["A"]
        selected_manager = self.manager.select_columns(columns)
        expected_data = self.data.select(columns)
        assert_frame_equal(selected_manager.data, expected_data)

    def test_select_cells(self) -> None:
        cells = [
            TableCoordinate(column_name="A", row_id=0),
            TableCoordinate(column_name="B", row_id=1),
            TableCoordinate(column_name="C", row_id=2),
            TableCoordinate(column_name="D", row_id=1),
            TableCoordinate(column_name="E", row_id=0),
        ]
        selected_cells = self.manager.select_cells(cells)
        expected_cells = [
            TableCell(column="A", row=0, value=1),
            TableCell(column="B", row=1, value="b"),
            TableCell(column="C", row=2, value=3.0),
            TableCell(column="D", row=1, value=False),
            TableCell(column="E", row=0, value=datetime.datetime(2021, 1, 1)),
        ]
        assert selected_cells == expected_cells

    def test_drop_columns(self) -> None:
        columns = ["A"]
        dropped_manager = self.manager.drop_columns(columns)
        expected_data = self.data.drop(columns)
        assert_frame_equal(dropped_manager.data, expected_data)

    def test_get_row_headers(self) -> None:
        expected_headers = []
        assert self.manager.get_row_headers() == expected_headers

    def test_is_type(self) -> None:
        assert self.manager.is_type(self.data)
        assert not self.manager.is_type("not a dataframe")

    def test_get_field_types(self) -> None:
        import polars as pl

        expected_field_types = [
            ("A", ("integer", "Int64")),
            ("B", ("string", "String")),
            ("C", ("number", "Float64")),
            ("D", ("boolean", "Boolean")),
            ("E", ("datetime", "Datetime(time_unit='us', time_zone=None)")),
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
            }
        )
        expected_field_types = [
            ("A", ("integer", "Int64")),
            ("B", ("string", "String")),
            ("C", ("number", "Float64")),
            ("D", ("boolean", "Boolean")),
            ("E", ("unknown", "Object")),
            ("F", ("unknown", "Unknown")),
            ("G", ("unknown", "Object")),
            ("H", ("datetime", "Datetime(time_unit='us', time_zone=None)")),
            ("I", ("string", "String")),
            ("J", ("string", "String")),
        ]
        assert (
            NarwhalsTableManager.from_dataframe(complex_data).get_field_types()
            == expected_field_types
        )

    def test_limit(self) -> None:
        limited_manager = self.manager.take(1, 0)
        expected_data = self.data.head(1)
        assert_frame_equal(limited_manager.data, expected_data)

    def test_take(self) -> None:
        assert self.manager.take(1, 0).data["A"].to_list() == [1]
        assert self.manager.take(2, 0).data["A"].to_list() == [1, 2]
        assert self.manager.take(2, 1).data["A"].to_list() == [2, 3]
        assert self.manager.take(2, 2).data["A"].to_list() == [3]

    def test_take_lazyframe(self) -> None:
        lazy_df = self.data.lazy()
        lazy_manager = NarwhalsTableManager.from_dataframe(lazy_df)

        assert lazy_manager.take(1, 0).data.collect()["A"].to_list() == [1]
        assert lazy_manager.take(2, 0).data.collect()["A"].to_list() == [1, 2]

        assert lazy_manager.take(2, 1).data.collect()["A"].to_list() == [2, 3]
        assert lazy_manager.take(2, 2).data.collect()["A"].to_list() == [3]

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

    def test_summary_integer(self) -> None:
        column = "A"
        summary = self.manager.get_stats(column)
        assert summary == ColumnStats(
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

    def test_summary_string(self) -> None:
        column = "B"
        summary = self.manager.get_stats(column)
        assert summary == ColumnStats(
            total=3,
            nulls=0,
            unique=3,
        )

    def test_summary_number(self) -> None:
        column = "C"
        summary = self.manager.get_stats(column)
        assert summary == ColumnStats(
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

    def test_summary_boolean(self) -> None:
        column = "D"
        summary = self.manager.get_stats(column)
        assert summary == ColumnStats(
            total=3,
            nulls=0,
            true=2,
            false=1,
        )

    def test_summary_datetime(self) -> None:
        column = "E"
        summary = self.manager.get_stats(column)
        assert summary == ColumnStats(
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

    def test_summary_date(self) -> None:
        import polars as pl

        data = pl.DataFrame(
            {
                "A": [datetime.date(2021, 1, 1), datetime.date(2021, 1, 2)],
            }
        )
        manager = NarwhalsTableManager.from_dataframe(data)
        summary = manager.get_stats("A")
        assert summary == ColumnStats(
            total=2,
            nulls=0,
            min=datetime.date(2021, 1, 1),
            max=datetime.date(2021, 1, 2),
            mean=datetime.datetime(2021, 1, 1, 12, 0),
            # median=datetime.datetime(2021, 1, 1, 12, 0),
        )

    def test_summary_does_fail_on_each_column(self) -> None:
        complex_data = self.get_complex_data()
        for column in complex_data.get_column_names():
            assert complex_data.get_stats(column) is not None

    def test_get_stats_unwraps_scalars_properly(self) -> None:
        """Test that get_stats properly unwraps narwhals scalars to Python primitives.

        This test ensures that the values returned in ColumnStats are proper Python
        primitives, not wrapped narwhals scalar objects. The unwrapping happens via
        unwrap_py_scalar in narwhals_table.py get_stats method.
        """
        import polars as pl

        data = pl.DataFrame(
            {
                "int_col": [1, 2, 3, 4, 5],
                "float_col": [1.5, 2.5, 3.5, 4.5, 5.5],
                "bool_col": [True, False, True, True, False],
            }
        )
        manager = NarwhalsTableManager.from_dataframe(data)

        int_stats = manager.get_stats("int_col")
        assert int_stats == ColumnStats(
            total=5,
            nulls=0,
            unique=5,
            min=1,
            max=5,
            mean=3.0,
            median=3.0,
            std=1.5811388300841898,
            p5=1.0,
            p25=2.0,
            p75=4.0,
            p95=5.0,
        )
        assert isinstance(int_stats.min, int)
        assert isinstance(int_stats.max, int)
        assert isinstance(int_stats.mean, float)

        float_stats = manager.get_stats("float_col")
        assert float_stats == ColumnStats(
            total=5,
            nulls=0,
            min=1.5,
            max=5.5,
            mean=3.5,
            median=3.5,
            unique=5,
            std=1.5811388300841898,
            p5=1.5,
            p25=2.5,
            p75=4.5,
            p95=5.5,
        )
        assert isinstance(float_stats.min, float)
        assert isinstance(float_stats.max, float)
        assert isinstance(float_stats.mean, float)

        bool_stats = manager.get_stats("bool_col")
        assert bool_stats == ColumnStats(
            total=5,
            nulls=0,
            true=3,
            false=2,
        )
        assert isinstance(bool_stats.true, int)
        assert isinstance(bool_stats.false, int)

    def test_bool_stats_exclude_nulls(self) -> None:
        import polars as pl

        data = pl.DataFrame({"b": [True, False, None, True, None]})
        manager = NarwhalsTableManager.from_dataframe(data)
        assert manager.get_stats("b") == ColumnStats(
            total=5,
            nulls=2,
            true=2,
            false=1,
        )

    def test_summary_all_nan_column_no_warning(self) -> None:
        import warnings

        import polars as pl

        data = pl.DataFrame({"A": [float("nan"), float("nan"), float("nan")]})
        manager = NarwhalsTableManager.from_dataframe(data)
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            stats = manager.get_stats("A")
        assert stats is not None
        assert stats.total == 3

    def test_sort_values(self) -> None:
        sorted_df = self.manager.sort_values(
            [SortArgs(by="A", descending=True)]
        ).data
        expected_df = self.data.sort("A", descending=True)
        assert_frame_equal(sorted_df, expected_df)

    def test_get_unique_column_values(self) -> None:
        column = "A"
        unique_values = self.manager.get_unique_column_values(column)
        assert unique_values == [1, 2, 3]

    def test_search(self) -> None:
        import polars as pl

        df = pl.DataFrame(
            {
                "A": [1, 2, 3],
                "B": ["foo", "bar", "baz"],
                "C": [True, False, True],
                "D": [["zz", "yyy"], [], []],
                "E": [1.1, 2.2, 3.3],
                "G": ["U", "T", "V"],
            }
        )
        manager = NarwhalsTableManager.from_dataframe(df)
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
        # TODO: Unsupported by narwhals
        assert manager.search("yyy").get_num_rows() == 0
        assert manager.search("y").get_num_rows() == 0

    def test_search_with_pandas_object_dtype(self) -> None:
        import pandas as pd

        # Create a pandas DataFrame with object dtype columns (mimicking real-world data)
        df = pd.DataFrame(
            {
                "metric": ["AdrAct30dCnt", "AdrAct7dCnt", "AdrActBlobCnt"],
                "full_name": [
                    "Addresses, active, monthly, count",
                    "Addresses, active, weekly, count",
                    "Addresses, active, blob, count",
                ],
                "description": [
                    "The sum count of unique addresses",
                    "The sum count of unique addresses",
                    "The sum count of unique addresses",
                ],
                "product": ["Network Data", "Network Data", "Network Data"],
                "category": ["Addresses", "Addresses", "Transactions"],
                "subcategory": ["Active", "Active", "Blobs"],
            }
        )

        manager = NarwhalsTableManager.from_dataframe(df)

        # This should work but might fail with "Can only use .str accessor with string values!"
        result = manager.search("flow")
        assert result.get_num_rows() == 0

        result = manager.search("active")
        assert (
            result.get_num_rows() == 3
        )  # Should match "active" in full_name (all rows) and subcategory

    def test_search_with_pandas_categorical(self) -> None:
        import pandas as pd

        # Create a pandas DataFrame with categorical columns
        df = pd.DataFrame(
            {
                "category": pd.Categorical(["cat1", "cat2", "cat3"]),
                "value": [1, 2, 3],
            }
        )

        manager = NarwhalsTableManager.from_dataframe(df)

        # Search for "cat" should match all rows
        result = manager.search("cat")
        assert result.get_num_rows() == 3

    def test_apply_formatting_does_not_modify_original_data(self) -> None:
        original_data = self.data.clone()
        format_mapping: FormatMapping = {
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
                "B": ["AAA", "B", "C"],
                "C": ["1.00", "2.00", "3.00"],
                "D": [False, True, False],
                "E": ["2021-01-01", "2021-01-02", "2021-01-03"],
            }
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_apply_formatting_with_empty_dataframe(self) -> None:
        import polars as pl

        empty_data = pl.DataFrame(
            {"A": []}
        )  # Create an empty DataFrame with a column
        manager = NarwhalsTableManager.from_dataframe(empty_data)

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
        manager_with_nan = NarwhalsTableManager.from_dataframe(data_with_nan)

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

        manager = NarwhalsTableManager.from_dataframe(data)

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
        manager = NarwhalsTableManager.from_dataframe(data)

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

        manager = NarwhalsTableManager.from_dataframe(data)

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
        manager = NarwhalsTableManager.from_dataframe(data)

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
            }
        )
        manager = NarwhalsTableManager.from_dataframe(data)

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


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "A": [
                20,
                9007199254740992,
            ],  # MAX_SAFE_INTEGER and MAX_SAFE_INTEGER + 1
            "B": [
                -20,
                -9007199254740992,
            ],  # MIN_SAFE_INTEGER and MIN_SAFE_INTEGER - 1
        },
        include=SUPPORTED_LIBS,
    ),
)
def test_to_json_bigint(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    json_data = json.loads(manager.to_json())

    assert json_data[0]["A"] == 20
    assert json_data[0]["B"] == -20

    # Large integers should be converted to objects
    assert json_data[1]["A"] == {BIGINT_KEY: "9007199254740992"}
    assert json_data[1]["B"] == {BIGINT_KEY: "-9007199254740992"}


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "A": [1, 2, 3],
            "B": ["a", "b", "c"],
            "C": [1.0, 2.0, 3.0],
        },
        include=SUPPORTED_LIBS,
    ),
)
def test_to_csv(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    assert isinstance(manager.to_csv(), bytes)


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "A": [1, 2, 3],
            "B": ["a", "b", "c"],
            "C": [1.0, 2.0, 3.0],
        },
    ),
)
def test_to_parquet(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    assert isinstance(manager.to_parquet(), bytes)


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "A": [1, 2, 3],
            "B": ["a", "b", "c"],
            "C": [1.0, 2.0, 3.0],
        },
    ),
)
def test_to_json(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    assert isinstance(manager.to_json(), bytes)


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes({"A": [1, 2, 3]}),
)
def test_to_json_format_mapping(df: Any) -> None:
    format_mapping = {"A": lambda x: x * 2}
    manager = NarwhalsTableManager.from_dataframe(df)
    json_data = manager.to_json(format_mapping)

    json_object = json.loads(json_data)
    assert json_object == [{"A": 2}, {"A": 4}, {"A": 6}]


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes({}, exclude=["ibis", "duckdb"]),
)
def test_empty_dataframe(df: Any) -> None:
    empty_manager = NarwhalsTableManager.from_dataframe(df)
    assert empty_manager.get_num_rows() == 0
    assert empty_manager.get_num_columns() == 0
    assert empty_manager.get_column_names() == []
    assert empty_manager.get_field_types() == []


@pytest.mark.parametrize(
    "df",
    create_dataframes({"value": range(5)}, include=["pandas", "pyarrow"]),
)
@pytest.mark.parametrize(
    ("count", "offset", "expected"),
    [(2, 0, [0, 1]), (2, 4, [4]), (2, 5, []), (0, 3, [])],
)
def test_take_lazy_without_native_slice(
    df: Any, count: int, offset: int, expected: list[int]
) -> None:
    source = nw.from_native(df).lazy()
    manager = NarwhalsTableManager.from_dataframe(source)

    page = manager.take(count, offset)

    assert json.loads(page.to_json_str()) == [
        {"value": value} for value in expected
    ]
    assert source.collect().to_dict(as_series=False) == {
        "value": list(range(5))
    }


@pytest.mark.parametrize(
    "df", create_dataframes({"A": [1, 2, 3]}, exclude=["duckdb"])
)
@pytest.mark.parametrize(("threshold", "expected"), [(0, 3), (1, 2), (3, 0)])
def test_filtered_row_count(df: Any, threshold: int, expected: int) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    filtered = manager.with_new_data(
        manager.data.filter(nw.col("A") > threshold)
    )
    assert filtered.get_num_rows() == expected
    assert filtered.get_num_rows() == expected
    assert manager.get_num_rows() == 3


@pytest.mark.requires("polars")
def test_lazy_unique_values_string_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import polars as pl

    manager = NarwhalsTableManager.from_dataframe(
        pl.LazyFrame({"A": [1, 1, 2, 3]})
    )
    collect = nw.LazyFrame.collect

    def collect_strings(frame: nw.LazyFrame[Any]) -> nw.DataFrame[Any]:
        if frame.collect_schema().dtypes() != [nw.String]:
            raise pl.exceptions.PanicException("unsupported type")
        result = collect(frame)
        assert result.shape == (2, 1)
        return result

    monkeypatch.setattr(nw.LazyFrame, "collect", collect_strings)
    values = set(manager.get_unique_column_values("A", limit=2))
    assert len(values) == 2
    assert values <= {"1", "2", "3"}


@pytest.mark.requires("polars")
def test_lazy_unique_values_propagate_read_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import polars as pl

    manager = NarwhalsTableManager.from_dataframe(pl.LazyFrame({"A": [1]}))
    collect = Mock(side_effect=OSError("read failed"))
    monkeypatch.setattr(nw.LazyFrame, "collect", collect)
    with pytest.raises(OSError, match="read failed"):
        manager.get_unique_column_values("A")
    collect.assert_called_once()


@pytest.mark.requires("polars")
def test_lazy_row_count_collects_only_scalar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import polars as pl

    collected_shapes: list[tuple[int, int]] = []
    collect = pl.LazyFrame.collect

    def record_collect(
        self: pl.LazyFrame, *args: Any, **kwargs: Any
    ) -> pl.DataFrame:
        result = collect(self, *args, **kwargs)
        collected_shapes.append(result.shape)
        return result

    monkeypatch.setattr(pl.LazyFrame, "collect", record_collect)
    manager = NarwhalsTableManager.from_dataframe(
        pl.LazyFrame({"A": [1, 2, 3], "B": [4, 5, 6]})
    )
    assert manager.get_num_rows(force=False) is None
    assert collected_shapes == []
    assert manager.get_num_rows() == 3
    assert manager.get_num_rows() == 3
    assert manager.get_num_rows(force=False) is None
    assert collected_shapes == [(1, 1)]


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"A": [1, 2, 3], "B": [None, None, None]}, exclude=["duckdb"]
    ),
)
def test_dataframe_with_all_null_column(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    summary = manager.get_stats("B")
    assert summary.nulls == 3
    assert summary.total == 3


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"A": [1, "two", 3.0, True]}, include=["polars"], strict=False
    ),
)
def test_dataframe_with_mixed_types(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    assert manager.get_field_type("A") == ("string", "String")


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_get_summary_all_types() -> None:
    dfs = create_dataframes(
        {
            "integer": [1, 2, 3],
            "float": [1.1, 2.2, 3.3],
            "string": ["a", "b", "c"],
            "boolean": [True, False, True],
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
            "list": [["a", "b"], ["c", "d"], ["e", "f"]],
            "null": [None, None, None],
            "duration": [
                datetime.timedelta(days=1),
                datetime.timedelta(hours=2),
                datetime.timedelta(minutes=3),
            ],
        },
        exclude=["duckdb", "ibis"],
    )

    error_count = 0
    for df in dfs:
        manager: NarwhalsTableManager[Any] = (
            NarwhalsTableManager.from_dataframe(df)
        )

        for column in manager.get_column_names():
            try:
                summary = manager._get_stats_internal(column)
                assert isinstance(summary, ColumnStats)
                assert summary.total == 3
            except Exception as e:
                error_count += 1
                print(f"Error getting summary for column {column}: {e}")

    assert error_count == 0, (
        f"Got {error_count} errors when getting column summaries"
    )


@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "int": [1, 2, 2, 3, 4, 4, 5],
            "float": [0.8, 1.2, 1.2, 1.6, 2.0, None, 2.4],
            "string": ["a", "b", "b", "c", "d", "d", "e"],
            "boolean": [True, False, False, True, False, False, True],
        },
        strict=False,
    ),
)
@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_get_bin_values(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    bin_values = manager.get_bin_values("int", 3)
    assert _round_bin_values(bin_values) == [
        BinValue(bin_start=1, bin_end=2.33, count=3),
        BinValue(bin_start=2.33, bin_end=3.67, count=1),
        BinValue(bin_start=3.67, bin_end=5.0, count=3),
    ]

    bin_values = manager.get_bin_values("float", 5)
    assert _round_bin_values(bin_values) == [
        BinValue(bin_start=0.8, bin_end=1.12, count=1),
        BinValue(bin_start=1.12, bin_end=1.44, count=2),
        BinValue(bin_start=1.44, bin_end=1.76, count=1),
        BinValue(bin_start=1.76, bin_end=2.08, count=1),
        BinValue(bin_start=2.08, bin_end=2.4, count=1),
    ]

    # Not supported for other column types
    bin_values = manager.get_bin_values("string", 10)
    assert bin_values == []

    bin_values = manager.get_bin_values("boolean", 10)
    assert bin_values == []


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "x": [
                0.0,
                1.0,
                1.0,
                2.0,
                None,
                float("nan"),
                float("inf"),
                -float("inf"),
            ]
        },
        exclude=["ibis"],
    ),
)
def test_histogram_counts_finite_values_once(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    assert manager.get_bin_values("x", 2) == [
        BinValue(0.0, 1.0, 3),
        BinValue(1.0, 2.0, 1),
    ]


@pytest.mark.requires("polars")
def test_polars_histogram_ignores_nan() -> None:
    import polars as pl

    frame = pl.DataFrame({"x": [0.0, 1.0, 2.0, float("nan")]})
    manager = NarwhalsTableManager.from_dataframe(frame)
    assert manager.get_bin_values("x", 2) == [
        BinValue(0.0, 1.0, 2),
        BinValue(1.0, 2.0, 1),
    ]


@pytest.mark.requires("polars", "pyarrow", "pandas")
def test_histogram_float_boundaries() -> None:
    import pandas as pd
    import polars as pl
    import pyarrow as pa

    # Multiplying the bin width by seven rounds differently from 7 / 9.
    edge = (1 / 9) * 7
    data = {"x": [0.0, edge, nextafter(edge, 1.0), 1.0, None]}
    for frame in (pl.DataFrame(data), pa.table(data), pd.DataFrame(data)):
        manager = NarwhalsTableManager.from_dataframe(frame)
        bins = manager.get_bin_values("x", 9)
        assert bins[6].bin_end == edge
        assert [b.count for b in bins] == [1, 0, 0, 0, 0, 0, 1, 1, 1]


@pytest.mark.parametrize(
    "df",
    create_dataframes({"x": [0.0, 5e-324, 1e-323]}, include=EAGER_LIBS),
)
def test_histogram_subnormal_width(df: Any) -> None:
    bins = NarwhalsTableManager.from_dataframe(df).get_bin_values("x", 9)
    assert [b for b in bins if b.count] == [
        BinValue(0.0, 0.0, 1),
        BinValue(0.0, 5e-324, 1),
        BinValue(5e-324, 1e-323, 1),
    ]


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "values",
    [
        [2**53, 2**53 + 1, 2**53 + 2],
        [-1e308, 0.0, 1e308],
    ],
)
def test_histogram_extreme_bounds(values: list[int] | list[float]) -> None:
    import polars as pl

    manager = NarwhalsTableManager.from_dataframe(pl.DataFrame({"x": values}))
    low, middle, high = values
    assert manager.get_bin_values("x", 2) == [
        BinValue(low, middle, 2),
        BinValue(middle, high, 1),
    ]


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    ("low", "high"),
    [
        (5e-324, 1e-323),
        (nextafter(1.1, 0), 1.1),
        (2**51, 2**51 + 1),
        (-(2**53) - 1, -(2**53)),
        (2**63 - 3, 2**63 - 1),
    ],
)
def test_histogram_narrow_range(low: float, high: float) -> None:
    import polars as pl

    manager = NarwhalsTableManager.from_dataframe(
        pl.DataFrame({"x": [low, high]})
    )
    bins = manager.get_bin_values("x", 9)
    assert len(bins) == 9
    for i, b in enumerate(bins):
        assert low <= b.bin_start <= b.bin_end <= high
        assert b.count == sum(
            (i == 0 or b.bin_start < value) and value <= b.bin_end
            for value in (low, high)
        )


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_histogram_constant_and_missing() -> None:
    import polars as pl

    df = pl.DataFrame(
        {"constant": [2, None, 2], "missing": [None] * 3},
        schema_overrides={"missing": pl.Float64},
    )
    manager = NarwhalsTableManager.from_dataframe(df)
    assert manager.get_bin_values("constant", 9) == [BinValue(2, 2, 2)]
    assert manager.get_bin_values("missing", 9) == []


def _round_bin_values(bin_values: list[BinValue]) -> list[BinValue]:
    return [
        BinValue(
            bin_start=round(bin_value.bin_start, 2),
            bin_end=round(bin_value.bin_end, 2),
            count=bin_value.count,
        )
        for bin_value in bin_values
    ]


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"decimals": [Decimal(i) for i in range(201)]},
        exclude=[
            # Pandas doesn't support decimal types (instead is Object)
            "pandas"
        ],
    ),
)
def test_get_bin_values_decimal(df: Any) -> None:
    """Test that get_bin_values works correctly with decimal columns."""
    dtype = nw.from_native(df).collect_schema()["decimals"]
    assert dtype.is_decimal(), (
        f"Decimal column not found in schema: {dtype} (type {type(df)})"
    )

    manager = NarwhalsTableManager.from_dataframe(df)

    # This should not raise an error
    bin_values = manager.get_bin_values("decimals", 5)

    # Verify we got valid bin values
    assert len(bin_values) == 5
    assert all(isinstance(bv, BinValue) for bv in bin_values)
    assert all(isinstance(bv.count, int) for bv in bin_values)
    assert all(isinstance(bv.bin_start, (int, float)) for bv in bin_values)
    assert all(isinstance(bv.bin_end, (int, float)) for bv in bin_values)

    # Verify the bins cover the expected range (0 to 200)
    assert bin_values[0].bin_start == 0.0
    assert bin_values[-1].bin_end == 200.0

    # Verify all rows are counted
    total_count = sum(bv.count for bv in bin_values)
    assert total_count == 201


@pytest.mark.requires("polars", "pyarrow", "pandas")
@pytest.mark.parametrize("year", [1960, 2021])
def test_histogram_fractional_microsecond_edges(year: int) -> None:
    values = [datetime.datetime(year, 1, 1, microsecond=i) for i in range(3)]
    low, middle, high = values
    for frame in create_dataframes({"x": values}, include=EAGER_LIBS):
        bins = NarwhalsTableManager.from_dataframe(frame).get_bin_values(
            "x", 3
        )
        assert bins == [
            BinValue(low, low, 1),
            BinValue(low, middle, 1),
            BinValue(middle, high, 1),
        ]


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "int": [1, 2, 3, 4, 5],
            "time": [
                datetime.time(12, 0, 0),
                datetime.time(13, 0, 0),
                datetime.time(14, 0, 0),
                datetime.time(15, 0, 0),
                datetime.time(16, 0, 0),
            ],
            "dates_with_nulls": [
                datetime.datetime(2021, 1, 1),
                datetime.datetime(2021, 1, 2),
                datetime.datetime(2021, 1, 3),
                None,
                None,
            ],
            "datetime_1_day": [
                datetime.datetime(2021, 1, 1, 1, 1, 1),
                datetime.datetime(2021, 1, 1, 2, 2, 2),
                datetime.datetime(2021, 1, 1, 3, 3, 3),
                datetime.datetime(2021, 1, 1, 4, 4, 4),
                datetime.datetime(2021, 1, 1, 5, 5, 5),
            ],
            "timedelta": [
                datetime.timedelta(days=1, hours=1, minutes=1, seconds=1),
                datetime.timedelta(days=2, hours=2, minutes=2, seconds=2),
                datetime.timedelta(days=3, hours=3, minutes=3, seconds=3),
                datetime.timedelta(days=4, hours=4, minutes=4, seconds=4),
                datetime.timedelta(days=5, hours=5, minutes=5, seconds=5),
            ],
            "datetime_with_tz": [
                datetime.datetime(2021, 1, 1, tzinfo=datetime.UTC),
                datetime.datetime(2021, 2, 1, tzinfo=datetime.UTC),
                datetime.datetime(2021, 3, 1, tzinfo=datetime.UTC),
                datetime.datetime(2021, 4, 1, tzinfo=datetime.UTC),
                datetime.datetime(2021, 5, 1, tzinfo=datetime.UTC),
            ],
            "dates_multiple": [
                datetime.date(2021, 1, 1),
                datetime.date(2021, 1, 1),
                datetime.date(2021, 1, 1),
                datetime.date(2021, 1, 1),
                datetime.date(2021, 1, 1),
            ],
        },
        exclude=["ibis"],
    ),
)
class TestGetBinValuesTemporal:
    # Testing the exact values are quite flaky,
    # so instead we just test the count and length of the bin values

    def _normalize_bin_values(
        self, bin_values: list[BinValue]
    ) -> list[BinValue]:
        import pandas as pd

        return [
            BinValue(
                bin_start=pd.Timestamp(bin_value.bin_start),
                bin_end=pd.Timestamp(bin_value.bin_end),
                count=bin_value.count,
            )
            for bin_value in bin_values
        ]

    def test_datetime(self, df: Any) -> None:
        manager = NarwhalsTableManager.from_dataframe(df)
        bin_values = manager.get_bin_values("datetime_1_day", 3)
        assert len(bin_values) == 3
        assert sum(bin_value.count for bin_value in bin_values) == 5

        assert bin_values[0].count == 2
        assert bin_values[1].count == 1
        assert bin_values[2].count == 2

    def test_dates_with_nulls(self, df: Any) -> None:
        manager = NarwhalsTableManager.from_dataframe(df)
        bin_values = manager.get_bin_values("dates_with_nulls", 3)
        assert len(bin_values) == 3
        assert sum(bin_value.count for bin_value in bin_values) == 3

        assert bin_values[0].count == 1
        assert bin_values[1].count == 1
        assert bin_values[2].count == 1

    def test_get_bin_values_time(self, df: Any) -> None:
        import pandas as pd

        manager = NarwhalsTableManager.from_dataframe(df)
        bin_values = manager.get_bin_values("time", 3)

        # Pandas doesn't support time types
        if isinstance(df, pd.DataFrame):
            assert bin_values == []
            return

        assert len(bin_values) == 3
        assert sum(bin_value.count for bin_value in bin_values) == 5

        assert bin_values[0].count == 2
        assert bin_values[1].count == 1
        assert bin_values[2].count == 2

    @pytest.mark.xfail(reason="Timedelta is not supported yet", strict=False)
    def test_timedelta(self, df: Any) -> None:
        manager = NarwhalsTableManager.from_dataframe(df)
        bin_values = manager.get_bin_values("timedelta", 3)

        assert bin_values == [
            BinValue(
                bin_start=datetime.timedelta(
                    days=1, hours=1, minutes=1, seconds=1
                ),
                bin_end=datetime.timedelta(
                    days=2, hours=2, minutes=2, seconds=2
                ),
                count=1,
            )
        ]

    def test_datetime_with_tz(self, df: Any) -> None:
        manager = NarwhalsTableManager.from_dataframe(df)
        bins = manager.get_bin_values("datetime_with_tz", 3)
        start = datetime.datetime(2021, 1, 1, tzinfo=datetime.UTC)
        # January 1 to May 1 spans exactly 120 days.
        edges = [start + datetime.timedelta(days=40 * i) for i in range(4)]
        assert bins == [
            BinValue(edges[0], edges[1], 2),
            BinValue(edges[1], edges[2], 1),
            BinValue(edges[2], edges[3], 2),
        ]

    def test_dates_multiple(self, df: Any) -> None:
        manager = NarwhalsTableManager.from_dataframe(df)
        bin_values = manager.get_bin_values("dates_multiple", 3)

        assert len(bin_values) == 1
        assert bin_values[0].count == 5


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "old_dates": [
                datetime.datetime.fromisoformat("1902-01-01 00:00:00"),
                datetime.datetime.fromisoformat("2020-01-01 00:00:00"),
                datetime.datetime.fromisoformat("2020-01-02 00:00:00"),
                datetime.datetime.fromisoformat("2020-01-03 00:00:00"),
                datetime.datetime.fromisoformat("2020-01-04 00:00:00"),
                datetime.datetime.fromisoformat("2020-01-05 00:00:00"),
                datetime.datetime.fromisoformat("2020-01-06 00:00:00"),
                datetime.datetime.fromisoformat("2020-01-07 00:00:00"),
                datetime.datetime.fromisoformat("2020-01-08 00:00:00"),
                datetime.datetime.fromisoformat("2020-01-09 00:00:00"),
                datetime.datetime.fromisoformat("2020-01-10 00:00:00"),
            ]
        },
        exclude=["ibis"],
    ),
)
class TestOldDates:
    """Test handling of old dates (pre-1970) that cause OSError on Windows."""

    def test_get_bin_values_with_old_dates(self, df: Any) -> None:
        """
        Test that get_bin_values works with timestamps before Unix epoch.

        This reproduces issue #7469 where dates like 1902-01-01 cause
        OSError: [Errno 22] Invalid argument on Windows when using
        datetime.fromtimestamp().
        """
        manager = NarwhalsTableManager.from_dataframe(df)
        # Should not raise OSError even with old dates
        bin_values = manager.get_bin_values("old_dates", 3)

        # Verify we get valid bin values
        assert len(bin_values) > 0
        assert all(
            isinstance(bv.bin_start, (datetime.datetime, type(None)))
            for bv in bin_values
        )
        assert all(
            isinstance(bv.bin_end, (datetime.datetime, type(None)))
            for bv in bin_values
        )
        # Total count should be 11 (all rows)
        assert sum(bin_value.count for bin_value in bin_values) == 11


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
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
    ),
)
def test_search_treats_query_as_literal(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    assert manager.search("^[ab]").get_num_rows() == 0
    assert manager.search("c++").get_num_rows() == 2
    assert manager.search("C++ G").get_num_rows() == 1
    assert manager.search("a.b").get_num_rows() == 0
    assert manager.search("Σ").get_num_rows() == 3
    assert manager.search("İ").get_num_rows() == 1


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {f"col_{i}": ["a", "b", "c"] for i in range(1, 500)}
        | {"col_0": ["target", "b", "c"]},
        exclude=["ibis", "duckdb"],
    ),
)
def test_search_wide_dataframe(df: Any) -> None:
    """Regression test: search must not crash on wide tables (GitHub #8449)."""
    manager = NarwhalsTableManager.from_dataframe(df)

    result = manager.search("target")
    assert result.get_num_rows() == 1

    result = manager.search("b")
    assert result.get_num_rows() == 1

    result = manager.search("nonexistent")
    assert result.get_num_rows() == 0


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes({"A": [3, 1, None, 2]}),
)
def test_sort_values_with_nulls(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    sorted_manager: NarwhalsTableManager[Any] = manager.sort_values(
        [SortArgs(by="A", descending=True)]
    )
    assert sorted_manager.as_frame()["A"].head(3).to_list() == [3, 2, 1]
    last = unwrap_py_scalar(sorted_manager.as_frame()["A"].tail(1).item())
    assert last is None or isnan(last)

    # ascending
    sorted_manager = manager.sort_values([SortArgs(by="A", descending=False)])
    assert sorted_manager.as_frame()["A"].head(3).to_list() == [1, 2, 3]
    last = unwrap_py_scalar(sorted_manager.as_frame()["A"].tail(1).item())
    assert last is None or isnan(last)


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "A": [1, 2, 3, 4],  # Integer
            "B": ["a", "b", "c", "d"],  # String
            "C": [
                datetime.datetime(2021, 1, 1, tzinfo=datetime.UTC),
                datetime.datetime(2021, 1, 2, tzinfo=datetime.UTC),
                datetime.datetime(2021, 1, 3, tzinfo=datetime.UTC),
                datetime.datetime(2021, 1, 4, tzinfo=datetime.UTC),
            ],  # Datetime with timezone
            "D": [1.1, 2.2, 3.3, 4.4],  # Float
            "E": [True, False, True, False],  # Boolean
            "F": [None, "b", "c", None],  # Mixed with nulls
            "G": [
                datetime.date(2021, 1, 1),
                datetime.date(2021, 1, 2),
                datetime.date(2021, 1, 3),
                datetime.date(2021, 1, 4),
            ],  # Date
            "H": [10_000, -5_000, 0, 999_999],  # Large integers
            "I": [
                float("inf"),
                float("-inf"),
                float("nan"),
                1.0,
            ],  # Special floats
            "J": ["", "  ", "test", "\t\n"],  # Whitespace strings
            "K": [b"bytes1", b"bytes2", b"bytes3", b"bytes4"],  # Bytes
        },
        exclude=NON_EAGER_LIBS,
    ),
)
def test_get_sample_values(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)

    # Integer
    sample_values = manager.get_sample_values("A")
    assert sample_values == [1, 2, 3]

    # String
    sample_values = manager.get_sample_values("B")
    assert sample_values == ["a", "b", "c"]

    # Datetime with timezone
    sample_values = manager.get_sample_values("C")
    assert (
        sample_values
        == [
            "2021-01-01 00:00:00",
            "2021-01-02 00:00:00",
            "2021-01-03 00:00:00",
        ]
        # Polars on windows is missing timezone info
        or sample_values == []
    )

    # Float
    sample_values = manager.get_sample_values("D")
    assert sample_values == [1.1, 2.2, 3.3]

    # Boolean
    sample_values = manager.get_sample_values("E")
    assert sample_values == [True, False, True]

    # Mixed with nulls
    sample_values = manager.get_sample_values("F")
    assert sample_values == ["None", "b", "c"]

    # Date
    sample_values = manager.get_sample_values("G")
    # Polars on windows is missing timezone info
    assert sample_values == [
        "2021-01-01",
        "2021-01-02",
        "2021-01-03",
    ] or sample_values == [
        "2021-01-01 00:00:00",
        "2021-01-02 00:00:00",
        "2021-01-03 00:00:00",
    ]

    # Large integers
    sample_values = manager.get_sample_values("H")
    assert sample_values == [10_000, -5_000, 0]

    # Special floats
    sample_values = manager.get_sample_values("I")
    assert len(sample_values) == 3

    # Whitespace strings
    sample_values = manager.get_sample_values("J")
    assert sample_values == ["", "  ", "test"]

    # Bytes
    sample_values = manager.get_sample_values("K")
    assert sample_values == ["b'bytes1'", "b'bytes2'", "b'bytes3'"]


@pytest.mark.skipif(not HAS_DEPS, reason="polars not installed")
def test_get_sample_values_nested_struct_is_bounded() -> None:
    import polars as pl

    def build_payload(row_idx: int, depth: int):
        base = {
            "kind": chr(65 + (row_idx % 26)),
            "scores": [row_idx + 1, row_idx + 2, row_idx + 3],
            "meta": {"city": "Zurich", "active": row_idx % 2 == 0},
        }
        if depth == 0:
            return base
        return {
            "level": depth,
            "items": [
                base,
                {
                    "branch": row_idx,
                    "child": build_payload(row_idx, depth - 1),
                },
            ],
            "summary": {"row": row_idx, "depth": depth},
        }

    df = pl.DataFrame({"payload": [build_payload(i, 8) for i in range(3)]})
    manager = NarwhalsTableManager.from_dataframe(
        nw.from_native(df, eager_only=True)
    )

    t0 = time.perf_counter()
    samples = manager.get_sample_values("payload")
    elapsed = time.perf_counter() - t0

    assert len(samples) == 3
    assert elapsed < 1.0, (
        f"get_sample_values took {elapsed:.2f}s (expected < 1s)"
    )
    for s in samples:
        assert isinstance(s, str)
        assert len(s) < 1_000_000


@pytest.mark.skipif(not HAS_DEPS, reason="polars not installed")
def test_get_sample_values_nested_struct_is_json() -> None:
    import polars as pl

    df = pl.DataFrame({"x": [{"a": 1, "b": [1, 2, 3]}]})
    manager = NarwhalsTableManager.from_dataframe(
        nw.from_native(df, eager_only=True)
    )

    samples = manager.get_sample_values("x")
    assert len(samples) == 1
    assert samples[0].startswith('{"')
    parsed = json.loads(samples[0])
    assert parsed == {"a": 1, "b": [1, 2, 3]}


@pytest.mark.skipif(not HAS_DEPS, reason="polars not installed")
def test_get_sample_values_nested_struct_with_non_json_leaf() -> None:
    import polars as pl

    df = pl.DataFrame({"x": [{"when": datetime.datetime(2026, 1, 1), "n": 1}]})
    manager = NarwhalsTableManager.from_dataframe(
        nw.from_native(df, eager_only=True)
    )
    samples = manager.get_sample_values("x")
    assert len(samples) == 1
    assert "2026" in samples[0]


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "A": [1, 2, 3, 3, 3, None, None],
            "B": [4, 5, 6, 6, 6, None, None],
        },
        include=SUPPORTED_LIBS,
    ),
)
def test_calculate_top_k_rows(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    result = manager.calculate_top_k_rows("A", 10)
    normalized_result = _normalize_result(result)

    # Pandas considers None as nan sometimes
    none_value = NAN_VALUE if nw.dependencies.is_pandas_dataframe(df) else None
    assert normalized_result == [(3, 3), (none_value, 2), (1, 1), (2, 1)]

    # Test with limit
    result = manager.calculate_top_k_rows("A", 2)
    normalized_result = _normalize_result(result)
    assert normalized_result == [(3, 3), (none_value, 2)]


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"__len_count__": ["b", "a", "c", "c"]}, include=SUPPORTED_LIBS
    ),
)
def test_top_k_count_name_collision(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    assert manager.calculate_top_k_rows("__len_count__", 2) == [
        ("c", 2),
        ("a", 1),
    ]


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"A": [[1, 2], [1, 2], [3, 4]]}, include=["polars", "pandas"]
    ),
)
def test_calculate_top_k_rows_nested_lists(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    result = manager.calculate_top_k_rows("A", 10)
    assert result == [([1, 2], 2), ([3, 4], 1)]


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"A": [{"a": 1, "b": 2}, {"a": 1, "b": 2}, {"a": 3, "b": 4}]},
        include=["polars", "pandas"],
    ),
)
def test_calculate_top_k_rows_dicts(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    result = manager.calculate_top_k_rows("A", 10)
    assert result == [({"a": 1, "b": 2}, 2), ({"a": 3, "b": 4}, 1)]


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"A": [float("nan"), float("nan"), float("nan"), 1.0, 2.0, 2.0]},
        include=SUPPORTED_LIBS,
    ),
)
def test_calculate_top_k_rows_with_nan(df: Any) -> None:
    """Test that NaN values are converted to NAN_VALUE string in calculate_top_k_rows."""

    manager = NarwhalsTableManager.from_dataframe(df)
    result = manager.calculate_top_k_rows("A", 10)

    # Ibis serializes nans as None
    none_value = None if nw.dependencies.is_ibis_table(df) else NAN_VALUE
    # NaN values should be converted to NAN_VALUE string
    assert result == [(none_value, 3), (2.0, 2), (1.0, 1)]


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "A": [
                float("nan"),
                float("nan"),
                float("inf"),
                float("inf"),
                float("-inf"),
                1.0,
                2.0,
            ]
        },
        include=SUPPORTED_LIBS,
    ),
)
def test_calculate_top_k_rows_with_all_special_floats(df: Any) -> None:
    """Test that NaN, positive infinity, and negative infinity are all handled correctly."""
    manager = NarwhalsTableManager.from_dataframe(df)
    result = manager.calculate_top_k_rows("A", 10)

    # Ibis serializes nans as None
    none_value = None if nw.dependencies.is_ibis_table(df) else NAN_VALUE

    pandas_pyarrow_ibis = (
        nw.dependencies.is_pandas_dataframe(df)
        or nw.dependencies.is_pyarrow_table(df)
        or nw.dependencies.is_ibis_table(df)
    )

    # Different libraries order NaNs and Infs differently
    if pandas_pyarrow_ibis:
        assert result == [
            (none_value, 2),
            (POSITIVE_INF, 2),
            (NEGATIVE_INF, 1),
            (1.0, 1),
            (2.0, 1),
        ]
    else:
        assert result == [
            (POSITIVE_INF, 2),
            (NAN_VALUE, 2),
            (NEGATIVE_INF, 1),
            (1.0, 1),
            (2.0, 1),
        ]


def _normalize_result(result: list[tuple[Any, int]]) -> list[tuple[Any, int]]:
    """Normalize None and NaN values for comparison."""
    out: list[tuple[Any, int]] = []
    for val, count in result:
        if isinstance(val, (float, int)) and isnan(val):
            val = NAN_VALUE
        out.append((val, count))
    return out


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "A": [1, 2, 3, 4],  # Integer
            "B": ["a", "b", "c", "d"],  # String
        },
        exclude=EAGER_LIBS,
    ),
)
def test_get_sample_values_with_non_lazy_df(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    sample_values = manager.get_sample_values("A")
    assert sample_values == []
    sample_values = manager.get_sample_values("B")
    assert sample_values == []


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"A": [1, 2, 3, 4], "B": ["a", "b", "c", "d"]},
        include=["ibis", "duckdb"],
    ),
)
def test_get_sample_values_with_metadata_only_frame(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    sample_values = manager.get_sample_values("A")
    assert sample_values == []
    sample_values = manager.get_sample_values("B")
    assert sample_values == []


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_get_column_names_with_timestamp_columns() -> None:
    """Test that get_column_names converts timestamp column names to strings."""
    import pandas as pd

    # Create a DataFrame with timestamp column names
    df = pd.DataFrame(
        {
            pd.Timestamp("2021-01-01"): [1, 2, 3],
            pd.Timestamp("2021-01-02"): [4, 5, 6],
            "regular_column": [7, 8, 9],
        }
    )

    manager = get_table_manager(df)
    column_names = manager.get_column_names()

    # All column names should be strings
    assert all(isinstance(name, str) for name in column_names), column_names
    assert set(column_names) == {
        "2021-01-01 00:00:00",
        "2021-01-02 00:00:00",
        "regular_column",
    }


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_get_sample_values_returns_primitives() -> None:
    """Test that get_sample_values always returns primitive types."""
    import polars as pl

    def is_primitive(value: Any) -> bool:
        return isinstance(
            value,
            (
                str,
                int,
                float,
                bool,
                type(None),
                datetime.datetime,
                datetime.date,
            ),
        )

    class Enum:
        A = "a"
        B = "b"
        C = "c"

    # Create a DataFrame with various types including categorical/enum-like columns
    df = pl.DataFrame(
        {
            "category": pl.Series(["A", "B", "C"], dtype=pl.Categorical),
            "mixed": pl.Series(["str", "123", "45.67"]),
            "list": pl.Series([[1, 2, 3], [4, 5, 6], [7, 8, 9]]),
            "dict": pl.Series(
                [
                    {"a": 1, "b": Enum.A},
                    {"c": 3, "d": Enum.B},
                    {"e": 5, "f": Enum.C},
                ]
            ),
            "enum": pl.Series([Enum.A, Enum.B, Enum.C]),
            "dates": [
                datetime.datetime(2021, 1, 1),
                datetime.datetime(2021, 1, 2),
                datetime.datetime(2021, 1, 3),
            ],
        },
    )

    manager: NarwhalsTableManager[Any] = NarwhalsTableManager.from_dataframe(
        df
    )

    # Verify all values are primitives
    for column in df.columns:
        values = manager.get_sample_values(column)
        for val in values:
            assert is_primitive(val), (
                f"Column {column} returned non-primitive or non-datetime value: {val} of type {type(val)}"
            )


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes({f"col_{i}": [1, 2, 3] for i in range(2000)}),
)
@pytest.mark.flaky(reruns=2)
def test_get_field_types_with_many_columns_is_performant(df: Any) -> None:
    manager = get_table_manager(df)

    start_time = time.time()
    manager.get_field_types()
    end_time = time.time()

    # This can be slow if get_field_types is not optimized.
    # https://github.com/marimo-team/marimo/issues/3107
    total_ms = (end_time - start_time) * 1000
    # A deadline of 500ms is sometimes exceeded on CI, we are guarding against
    # an n^2 regression so 1s is still fine.
    assert total_ms < 1000, (
        f"Total time: {total_ms}ms for {df.shape[1]} columns with {type(df)}"
    )


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes({"name": ["Alice", "Eve", None], "age": [25, 35, None]}),
)
def test_calculate_top_k_rows_caching(df: Any) -> None:
    manager = NarwhalsTableManager.from_dataframe(df)
    """Test that calculate_top_k_rows caching works correctly."""
    # First call should compute the result
    result1 = manager.calculate_top_k_rows("name", 10)

    # Second call with same args should use cache and return same object
    result2 = manager.calculate_top_k_rows("name", 10)
    assert result1 is result2

    # Different k value should compute new result
    result3 = manager.calculate_top_k_rows("name", 5)
    assert result3 is not result1

    # Different column name should compute new result
    result4 = manager.calculate_top_k_rows("age", 10)
    assert result4 is not result1


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes({"name": ["Alice", "Eve", None], "age": [25, 35, None]}),
)
def test_calculate_top_k_rows_cache_invalidation(df: Any) -> None:
    """Test that cache is properly invalidated when data changes."""
    manager = NarwhalsTableManager.from_dataframe(df)

    # Initial calculation
    result1 = manager.calculate_top_k_rows("name", 2)

    # Modify the data
    new_data = nw.from_dict(
        {
            "name": ["Alice", "Alice", "Eve", "Bob", None],
        },
        backend=nw.get_native_namespace(manager.as_frame()),
    )

    # Create a new manager with the new data
    manager = NarwhalsTableManager.from_dataframe(new_data)

    # New calculation should be performed and return different result
    result2 = manager.calculate_top_k_rows("name", 2)
    assert result2 is not result1  # Different result due to data change

    # Verify the actual results are different
    assert result1 != result2


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
class TestRichElements:
    """Tests for rich elements."""

    @pytest.fixture
    def rich_data(self) -> dict[str, Any]:
        return {"button": [button()]}

    @pytest.mark.skipif(
        not DependencyManager.pandas.has(), reason="Pandas not installed"
    )
    def test_pandas(self, rich_data: dict[str, Any]) -> None:
        import pandas as pd

        df = pd.DataFrame(rich_data)
        manager = NarwhalsTableManager.from_dataframe(df)
        json_data = json.loads(manager.to_json_str())

        # Pandas uses mimetype and data instead of _serialized_mime_bundle
        assert isinstance(json_data, list)
        assert isinstance(json_data[0], dict)
        assert isinstance(json_data[0]["button"], dict)

        assert json_data[0]["button"]["mimetype"] == "text/html"
        assert json_data[0]["button"]["data"].startswith("<marimo-ui-element")
        assert json_data[0]["button"]["data"].endswith("</marimo-ui-element>")

    @pytest.mark.parametrize(
        "df",
        create_dataframes(
            {"button": [button()]}, include=["duckdb", "polars", "lazy-polars"]
        ),
    )
    def test_rich_elements_default(self, df: Any) -> None:
        manager = NarwhalsTableManager.from_dataframe(df)
        json_data = json.loads(manager.to_json_str())

        assert isinstance(json_data, list)
        assert isinstance(json_data[0], dict)
        assert isinstance(json_data[0]["button"], dict)
        assert isinstance(
            json_data[0]["button"]["_serialized_mime_bundle"], dict
        )

        serialized_mime_bundle = json_data[0]["button"][
            "_serialized_mime_bundle"
        ]
        assert serialized_mime_bundle["mimetype"] == "text/html"
        assert serialized_mime_bundle["data"].startswith("<marimo-ui-element")
        assert serialized_mime_bundle["data"].endswith("</marimo-ui-element>")


@pytest.mark.requires("duckdb", "polars")
def test_duckdb_relation_without_pyarrow() -> None:
    import sys
    from unittest.mock import patch

    import duckdb

    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE t (A INTEGER, B VARCHAR)")
    con.execute("INSERT INTO t VALUES (1, 'x'), (2, 'y'), (3, 'x')")
    relation = con.sql("SELECT * FROM t")

    blocked_pyarrow = {
        name: None
        for name in list(sys.modules)
        if name == "pyarrow" or name.startswith("pyarrow.")
    }
    blocked_pyarrow["pyarrow"] = None

    with (
        patch.dict(sys.modules, blocked_pyarrow),
        patch.object(DependencyManager.pyarrow, "has", return_value=False),
    ):
        manager = get_table_manager(relation)
        assert manager.get_num_rows() == 3
        assert manager.get_column_names() == ["A", "B"]
        assert manager.get_field_types() == [
            ("A", ("integer", "Int32")),
            ("B", ("string", "String")),
        ]
        assert manager.get_stats("A").max == 3
        assert sorted(manager.get_unique_column_values("B")) == ["x", "y"]
        assert manager.calculate_top_k_rows("B", 2) == [("x", 2), ("y", 1)]
        page = manager.take(2, 0).as_frame()
        assert page.shape == (2, 2)
        assert page.get_column("A").to_list() == [1, 2]
