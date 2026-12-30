from __future__ import annotations

import datetime
import decimal
import json
import re
import unittest
import warnings
from math import isnan, nan
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import msgspec
import narwhals.stable.v2 as nw
import pytest

from marimo._data.models import ColumnStats
from marimo._dependencies.dependencies import DependencyManager
from marimo._output.data.data import BIGINT_KEY, sanitize_json_bigint
from marimo._plugins.ui._impl.table import SortArgs
from marimo._plugins.ui._impl.tables.format import FormatMapping
from marimo._plugins.ui._impl.tables.pandas_table import (
    PandasTableManagerFactory,
    _extension_column_needs_stringify,
    _stringify_preserving_nulls,
)
from marimo._plugins.ui._impl.tables.table_manager import TableManager
from tests.mocks import snapshotter

HAS_DEPS = DependencyManager.pandas.has() and DependencyManager.numpy.has()

snapshot = snapshotter(__file__)


def _normalize_pandas_dtypes(text: str) -> str:
    """Normalize pandas dtype strings for cross-version compatibility.

    Pandas 3.x changed:
    - datetime64[ns] -> datetime64[us] (or [s])
    - timedelta64[ns] -> timedelta64[us]
    - object -> str for string columns
    - interval resolutions changed accordingly
    - NaT/None serialization differences in to_dict() output

    Pandas 3.1 changed:
    - DatetimeIndex/TimedeltaIndex reprs wrap onto a new line before `dtype=`
    - TimedeltaIndex pads every element to the widest sub-second precision
      in the index, so `.000030` renders as `.000030000` next to a
      nanosecond-precision sibling

    Normalize all to pandas 2.x representations so snapshots work across versions.
    """
    text = re.sub(r"datetime64\[\w+\]", "datetime64[ns]", text)
    text = re.sub(r"timedelta64\[\w+\]", "timedelta64[ns]", text)
    # Pandas 3.x uses "str" instead of "object" for string columns.
    # Normalize ["string", "str"] -> ["string", "object"] for snapshot comparisons.
    text = re.sub(r'\["string",\s*"str"\]', '["string", "object"]', text)
    text = re.sub(r",\n\s+(dtype=)", r", \1", text)
    text = re.sub(r"(:\d{2}\.\d{6})000(?!\d)", r"\1", text)
    return text


def _normalize_pandas_json(text: str) -> str:
    """Normalize pandas JSON serialization for cross-version compatibility.

    Pandas 3.x changed how null/NaT values serialize in to_dict() output:
    - Some None values serialize as NaN instead of null
    - NaT timedelta values serialize as NaN instead of "NaT" string

    Normalize by replacing bare (unquoted) NaN with null for JSON comparison.
    """
    text = _normalize_pandas_dtypes(text)
    # Replace bare NaN (not inside quotes) with null for consistent JSON.
    # Match NaN preceded by : or , or [ (JSON value positions), not inside quotes.
    text = re.sub(r"(?<=[:,\[])NaN(?=[,\]\}])", "null", text)
    # Replace "NaT" string with null for consistent null representation.
    text = text.replace('"NaT"', "null")
    return text


def assert_frame_equal(a: Any, b: Any) -> None:
    import pandas as pd

    if isinstance(a, nw.DataFrame):
        a = a.to_native()
    if isinstance(b, nw.DataFrame):
        b = b.to_native()
    pd.testing.assert_frame_equal(a, b)


def assert_rows_equal_with_nan(
    actual: list[dict[str, Any]], expected: list[dict[str, Any]]
) -> None:
    assert len(actual) == len(expected)
    for actual_row, expected_row in zip(actual, expected, strict=True):
        assert actual_row.keys() == expected_row.keys()
        for key, expected_value in expected_row.items():
            actual_value = actual_row[key]
            if (
                isinstance(actual_value, float)
                and isinstance(expected_value, float)
                and isnan(actual_value)
                and isnan(expected_value)
            ):
                continue
            assert actual_value == expected_value


try:
    import pandas as pd
except ImportError:
    pd = Mock()


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
class TestPandasTableManager(unittest.TestCase):
    def get_complex_data(self) -> TableManager[Any]:
        import numpy as np
        import pandas as pd

        complex_data = pd.DataFrame(
            {
                "strings": ["a", "b", "c"],
                "bool": [True, False, True],
                "int": [1, 2, 3],
                "float": [1.0, 2.0, 3.0],
                "decimals": [
                    decimal.Decimal("-1.23"),
                    decimal.Decimal("NaN"),
                    decimal.Decimal("Infinity"),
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
                "nanosecond": [
                    pd.to_datetime(1490195805000000000, unit="ns"),
                    pd.to_datetime(1500000000000000000, unit="ns"),
                    pd.to_datetime(1510000000000000000, unit="ns"),
                ],
                "datetime_index": [
                    pd.to_datetime(
                        [1, 2, 3], unit="D", origin=pd.Timestamp("1960-01-01")
                    ),
                    pd.to_datetime([1, 2, 3], unit="D"),
                    pd.to_datetime([1, 2, 3], unit="D"),
                ],
                "period_range": pd.period_range(
                    start=pd.Period("2017Q1", freq="Q"),
                    end=pd.Period("2017Q3", freq="Q"),
                    freq="Q",
                ),
                "interval_range": pd.interval_range(
                    start=pd.Timestamp("2017-01-01"),
                    end=pd.Timestamp("2017-01-04"),
                ),
                "delta": [
                    pd.to_timedelta(["1 days 06:05:01.000030001"]),
                    pd.to_timedelta(["1 days 06:05:01.000030001", "15.5us"]),
                    pd.to_timedelta(
                        ["1 days 06:05:01.000030001", "15.5us", "nan"]
                    ),
                ],
                "none": [
                    pd.NaT,
                    np.nan,
                    pd.NA,
                ],
                "infs": [float("inf"), np.inf, -np.inf],
                "struct": [
                    {"a": 1, "b": 2},
                    {"a": 3, "b": 4},
                    {"a": 5, "b": 6},
                ],
                "list": pd.Series([[1, 2], [3, 4], [5, 6]]),
                "nested_lists": pd.Series([[[1, 2]], [[3, 4]], [[5, 6]]]),
                "objects": pd.Series(
                    [{"a": 1, "b": 2}, {"a": 3, "b": 4}, {"a": 5, "b": 6}]
                ),
                "nested_objects": pd.Series(
                    [
                        [{"a": 1, "b": 2}, {"a": 3, "b": 4}],
                        [{"a": 5, "b": 6}, {"a": 7, "b": 8}],
                        [{"a": 9, "b": 10}, {"a": 11, "b": 12}],
                    ]
                ),
                "nulls": pd.Series([None, "data", None]),
                "category": pd.Categorical(["cat", "dog", "mouse"]),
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
                "bytes": [
                    b"\x00\x00\x00\x00\x01\xc0U\xe8\xb1n1\xc0T@D\xf1?Bc\x95\x83",
                    b"world",
                    b"bytes",
                ],
            },
        )

        return self.factory.create()(complex_data)

    def setUp(self) -> None:
        import pandas as pd

        self.factory = PandasTableManagerFactory()
        self.data = pd.DataFrame(
            {
                # Integer
                "A": [1, 2, 3],
                # String
                "B": ["a", "b", " b"],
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
                # List
                "F": [[1, 2, 3], [4, 5, 6], [7, 8, 9]],
            }
        )
        self.manager = self.factory.create()(self.data)

    def test_package_name(self) -> None:
        assert self.factory.package_name() == "pandas"

    def test_to_csv(self) -> None:
        expected_csv = self.data.to_csv(index=False).encode("utf-8")
        assert self.manager.to_csv() == expected_csv

    def test_to_csv_datetime(self) -> None:
        D = pd.to_datetime("2024-12-17", errors="coerce")

        data = {
            "D timestamp": [D],
        }
        df = pd.DataFrame(data)
        manager = PandasTableManagerFactory.create()(df)
        assert "2024-12-17" in manager.to_csv().decode("utf-8")

    def test_to_csv_datetime_with_timezone(self) -> None:
        D = pd.to_datetime("2024-12-17", errors="coerce").tz_localize("UTC")

        data = {
            "D timestamp": [D],
        }
        df = pd.DataFrame(data)
        manager = PandasTableManagerFactory.create()(df)
        assert "2024-12-17 00:00:00+00:00" in manager.to_csv().decode("utf-8")

        # Different timezone
        D = pd.to_datetime("2024-12-17", errors="coerce").tz_localize(
            "America/New_York"
        )
        data = {
            "D timestamp": [D],
        }
        df = pd.DataFrame(data)
        manager = PandasTableManagerFactory.create()(df)
        assert "2024-12-17 00:00:00-05:00" in manager.to_csv().decode("utf-8")

    def test_to_csv_datetime_with_milliseconds(self) -> None:
        # Test that millisecond precision is preserved in CSV export
        base = pd.Timestamp("2024-11-21T12:34:56.123")
        data = {
            "event": ["start", "middle", "end"],
            "timestamp": [
                base,
                base + pd.Timedelta(milliseconds=4),
                base + pd.Timedelta(milliseconds=9),
            ],
        }
        df = pd.DataFrame(data)
        manager = PandasTableManagerFactory.create()(df)
        csv_output = manager.to_csv().decode("utf-8")

        # Verify millisecond precision is preserved
        assert "2024-11-21 12:34:56.123" in csv_output
        assert "2024-11-21 12:34:56.127" in csv_output
        assert "2024-11-21 12:34:56.132" in csv_output

    def test_to_csv_datetime_with_nanoseconds(self) -> None:
        base = pd.Timestamp("2024-11-21T12:34:56.123456789")
        data = {
            "event": ["start", "middle", "end"],
            "timestamp": [
                base,
                base + pd.Timedelta(nanoseconds=4),
                base + pd.Timedelta(nanoseconds=9),
            ],
        }
        df = pd.DataFrame(data)
        manager = PandasTableManagerFactory.create()(df)
        csv_output = manager.to_csv().decode("utf-8")
        assert "2024-11-21 12:34:56.123456789" in csv_output
        assert "2024-11-21 12:34:56.123456793" in csv_output
        assert "2024-11-21 12:34:56.123456798" in csv_output

    def test_to_csv_complex(self) -> None:
        complex_data = self.get_complex_data()
        # Cap the width to ensure different pandas versions do not churn snapshots
        with pd.option_context("display.width", 1000):
            data = complex_data.to_csv()
        assert isinstance(data, bytes)
        snapshot("pandas.csv", _normalize_pandas_dtypes(data.decode("utf-8")))

    def factory_create_json_from_df(self, df: Any) -> Any:
        if isinstance(df, pd.DataFrame):
            manager = self.factory.create()(df)
            return json.loads(manager.to_json().decode("utf-8"))

    def test_to_parquet(self) -> None:
        assert isinstance(self.manager.to_parquet(), bytes)

    def test_to_json(self) -> None:
        expected_json = sanitize_json_bigint(
            self.data.to_dict(orient="records")
        )
        actual_json = self.manager.to_json().decode("utf-8")
        assert actual_json == expected_json, "JSON not equal"

    def test_to_json_format_mapping(self) -> None:
        expected_json = sanitize_json_bigint(
            self.data.assign(A=self.data["A"] * 2).to_dict(orient="records")
        )
        format_mapping = {"A": lambda x: x * 2}
        actual_json = self.manager.to_json(format_mapping).decode("utf-8")
        assert actual_json == expected_json, "Format mapping not applied"

    def test_to_json_datetime_handling(self) -> None:
        timestamps = pd.DataFrame(
            {
                "timestamp": [pd.to_datetime("2024-12-17")],
                "timestamp_with_timezone": [
                    pd.to_datetime("2024-12-17").tz_localize("UTC")
                ],
            }
        )
        json_data = self.factory_create_json_from_df(timestamps)

        assert json_data[0]["timestamp"] == "2024-12-17 00:00:00"
        assert (
            json_data[0]["timestamp_with_timezone"]
            == "2024-12-17 00:00:00+00:00"
        )

    def test_to_json_complex_number_handling(self) -> None:
        df = pd.DataFrame({"complex": [1 + 2j]})
        json_data = self.factory_create_json_from_df(df)
        assert json_data[0]["complex"] == "(1+2j)"

    def test_to_json_stringified_dtypes_preserve_nulls(self) -> None:
        df = pd.DataFrame(
            {
                "complex": [1 + 2j, complex(nan, nan)],
                "date": [datetime.date(2020, 1, 1), None],
                "bytes": [b"ab", None],
            }
        )

        json_data = self.factory_create_json_from_df(df)

        assert json_data == [
            {
                "complex": "(1+2j)",
                "date": "2020-01-01",
                "bytes": "b'ab'",
            },
            {
                "complex": None,
                "date": None,
                "bytes": None,
            },
        ]

    def test_to_json_str_preserves_timedelta_nat_for_frontend(self) -> None:
        df = pd.DataFrame({"value": [pd.Timedelta(days=1), pd.NaT]})
        manager = self.factory.create()(df)

        assert manager.to_json_str(strict_json=False) == (
            '[{"value":"1 days 00:00:00"},{"value":"NaT"}]'
        )

    def test_to_json_str_converts_timedelta_nat_for_export(self) -> None:
        df = pd.DataFrame({"value": [pd.Timedelta(days=1), pd.NaT]})
        manager = self.factory.create()(df)

        assert manager.to_json_str(strict_json=True) == (
            '[{"value":"1 days 00:00:00"},{"value":null}]'
        )

    @pytest.mark.skipif(
        not DependencyManager.numpy.has(),
        reason="numpy not installed",
    )
    def test_to_json_numpy_complex_handling(self) -> None:
        import numpy as np

        df = pd.DataFrame({"complex": np.array([1 + 2j])})
        json_data = self.factory_create_json_from_df(df)
        assert json_data[0]["complex"] == "(1+2j)"

    def test_to_json_complex(self) -> None:
        complex_data = self.get_complex_data()
        data = complex_data.to_json()
        assert isinstance(data, bytes)
        snapshot("pandas.json", _normalize_pandas_json(data.decode("utf-8")))

    def test_to_json_index(self) -> None:
        data = pd.DataFrame({"a": [1, 2, 3]}, index=["c", "d", "e"])
        json_data = self.factory_create_json_from_df(data)
        assert json_data == [
            {"Index0": "c", "a": 1},
            {"Index0": "d", "a": 2},
            {"Index0": "e", "a": 3},
        ]

        # Named index
        data = pd.DataFrame(
            {"a": [1, 2, 3]}, index=pd.Index(["c", "d", "e"], name="index")
        )
        json_data = self.factory_create_json_from_df(data)
        assert json_data == [
            {"index": "c", "a": 1},
            {"index": "d", "a": 2},
            {"index": "e", "a": 3},
        ]

    def test_to_json_named_range_index(self) -> None:
        # Test for issue #7942: Named RangeIndex (pandas 3.0 behavior)
        # When setting a sequential integer column as index, pandas 3.0
        # creates a RangeIndex with a name instead of Int64Index
        x = [10, 20, -10, 20, 10]
        yr = list(range(2015, 2020))
        data = pd.DataFrame({"Year": yr, "Observation": x})
        data.set_index("Year", inplace=True)

        # Verify the index is a RangeIndex with a name (pandas 3.0+)
        # In pandas 2.x, this would be Int64Index, but both should work
        assert data.index.name == "Year"

        # The JSON should include the Year values
        json_data = self.factory_create_json_from_df(data)
        assert json_data == [
            {"Year": 2015, "Observation": 10},
            {"Year": 2016, "Observation": 20},
            {"Year": 2017, "Observation": -10},
            {"Year": 2018, "Observation": 20},
            {"Year": 2019, "Observation": 10},
        ]

        # Also verify row_headers are correct
        manager = self.factory.create()(data)
        assert manager.get_row_headers() == [("Year", ("integer", "int64"))]

    def test_to_json_multi_index(self) -> None:
        # Named index
        data = pd.DataFrame(
            {
                "a": [1, 2, 3],
                "b": [4, 5, 6],
            },
            index=pd.MultiIndex.from_tuples(
                [("x", 1), ("y", 2), ("z", 3)], names=["X", "Y"]
            ),
        )
        json_data = self.factory_create_json_from_df(data)
        assert json_data == [
            {"X": "x", "Y": 1, "a": 1, "b": 4},
            {"X": "y", "Y": 2, "a": 2, "b": 5},
            {"X": "z", "Y": 3, "a": 3, "b": 6},
        ]

    def test_to_json_multi_index_numeric(self) -> None:
        # MultiIndex with numeric levels
        data = pd.DataFrame(
            {
                "category": list("abab"),
                "num_col": [0, 0, 1, 1],
                "str_col": list("aabb"),
                "val": [1, 2, 3, 4],
            }
        )
        data_pivoted = data.pivot(
            index="category", columns=["num_col", "str_col"], values="val"
        )
        assert PandasTableManagerFactory.create()(data_pivoted) is not None

    def test_to_json_multi_index_unnamed(self) -> None:
        data = pd.DataFrame(
            {
                "a": [1, 2, 3],
                "b": [4, 5, 6],
            },
            index=pd.MultiIndex.from_tuples([("x", 1), ("y", 2), ("z", 3)]),
        )
        json_data = self.factory_create_json_from_df(data)
        assert json_data == [
            {"Index0": "x", "Index1": 1, "a": 1, "b": 4},
            {"Index0": "y", "Index1": 2, "a": 2, "b": 5},
            {"Index0": "z", "Index1": 3, "a": 3, "b": 6},
        ]

    def test_to_json_multi_index_unnamed_2(self) -> None:
        # Create a DataFrame with a MultiIndex where second level is unnamed
        df = pd.DataFrame(
            {
                "A": [1, 2, 3, 4],
                "B": [5, 6, 7, 8],
            },
            index=pd.MultiIndex.from_tuples(
                [("x", 1), ("x", 2), ("y", 1), ("y", 2)],
                names=["level1", None],  # Second level is unnamed
            ),
        )

        json_data = self.factory_create_json_from_df(df)
        # The unnamed second level is the first unnamed level, so it is "Index0"
        assert json_data == [
            {"level1": "x", "Index0": 1, "A": 1, "B": 5},
            {"level1": "x", "Index0": 2, "A": 2, "B": 6},
            {"level1": "y", "Index0": 1, "A": 3, "B": 7},
            {"level1": "y", "Index0": 2, "A": 4, "B": 8},
        ]

    def test_to_json_multi_index_unnamed_3(self) -> None:
        cols = pd.MultiIndex.from_tuples([("weight", "kg"), ("height", "m")])
        df = pd.DataFrame(
            [[1.0, 2.0], [3.0, 4.0]], index=["cat", "dog"], columns=cols
        )
        df = df.stack(future_stack=True)
        json_data = self.factory_create_json_from_df(df)
        expected = [
            {"Index0": "cat", "Index1": "kg", "weight": 1.0, "height": nan},
            {"Index0": "cat", "Index1": "m", "weight": nan, "height": 2.0},
            {"Index0": "dog", "Index1": "kg", "weight": 3.0, "height": nan},
            {"Index0": "dog", "Index1": "m", "weight": nan, "height": 4.0},
        ]
        assert_rows_equal_with_nan(json_data, expected)

    def test_flatten_non_trivial_index_named_single(self) -> None:
        import pandas as pd

        from marimo._plugins.ui._impl.tables.pandas_table import (
            _flatten_non_trivial_index,
        )

        df = pd.DataFrame({"v": [1, 2]}, index=pd.Index(["a", "b"], name="k"))
        out = _flatten_non_trivial_index(df)
        assert list(out.columns) == ["k", "v"]

    def test_flatten_non_trivial_index_trivial_range_noop(self) -> None:
        import pandas as pd

        from marimo._plugins.ui._impl.tables.pandas_table import (
            _flatten_non_trivial_index,
        )

        df = pd.DataFrame({"v": [1, 2]})
        out = _flatten_non_trivial_index(df)
        assert list(out.columns) == ["v"]

    def test_flatten_non_trivial_index_multiindex(self) -> None:
        import pandas as pd

        from marimo._plugins.ui._impl.tables.pandas_table import (
            _flatten_non_trivial_index,
        )

        idx = pd.MultiIndex.from_tuples([("x", 1), ("y", 2)], names=["a", "b"])
        df = pd.DataFrame({"v": [1, 2]}, index=idx)
        out = _flatten_non_trivial_index(df)
        assert list(out.columns) == ["a", "b", "v"]

    def test_flatten_non_trivial_index_unnamed_gets_indexed_names(
        self,
    ) -> None:
        import pandas as pd

        from marimo._plugins.ui._impl.tables.pandas_table import (
            _flatten_non_trivial_index,
        )

        # A single unnamed index becomes "Index0".
        df = pd.DataFrame({"v": [1, 2]}, index=pd.Index(["a", "b"]))
        out = _flatten_non_trivial_index(df)
        assert list(out.columns) == ["Index0", "v"]

        # The unnamed level of a partially-named MultiIndex is the first
        # unnamed level, so it is also "Index0".
        idx = pd.MultiIndex.from_tuples(
            [("x", 1), ("y", 2)], names=["a", None]
        )
        df2 = pd.DataFrame({"v": [1, 2]}, index=idx)
        out2 = _flatten_non_trivial_index(df2)
        assert list(out2.columns) == ["a", "Index0", "v"]

        # Two unnamed levels get distinct "Index0"/"Index1" names.
        idx3 = pd.MultiIndex.from_tuples([("x", 1), ("y", 2)])
        df3 = pd.DataFrame({"v": [1, 2]}, index=idx3)
        out3 = _flatten_non_trivial_index(df3)
        assert list(out3.columns) == ["Index0", "Index1", "v"]

    def test_flatten_non_trivial_index_synthetic_name_conflict(self) -> None:
        import pandas as pd

        from marimo._plugins.ui._impl.tables.pandas_table import (
            _flatten_non_trivial_index,
        )

        # A real column already named "Index0" forces the flattened index
        # column to be disambiguated rather than colliding.
        df = pd.DataFrame({"Index0": [1, 2]}, index=pd.Index(["a", "b"]))
        out = _flatten_non_trivial_index(df)
        assert list(out.columns) == ["Index0_index", "Index0"]

    def test_flatten_non_trivial_index_named_level_collides_with_generated(
        self,
    ) -> None:
        import pandas as pd

        from marimo._plugins.ui._impl.tables.pandas_table import (
            _flatten_non_trivial_index,
        )

        # A named level "Index0" alongside an unnamed level, whose generated
        # name would also be "Index0", must be disambiguated instead of
        # producing two identical columns.
        index = pd.MultiIndex.from_tuples(
            [("a", 1), ("b", 2)], names=["Index0", None]
        )
        df = pd.DataFrame({"v": [10, 20]}, index=index)
        out = _flatten_non_trivial_index(df)
        assert list(out.columns) == ["Index0", "Index0_index", "v"]

    def test_flatten_non_trivial_index_conflict_and_fallback_both_exist(
        self,
    ) -> None:
        import pandas as pd

        from marimo._plugins.ui._impl.tables.pandas_table import (
            _flatten_non_trivial_index,
        )

        # Both the colliding column "x" and its "_index" fallback already
        # exist, so disambiguation must keep appending until unique.
        df = pd.DataFrame(
            {"x": [1, 2], "x_index": [3, 4]},
            index=pd.Index(["a", "b"], name="x"),
        )
        out = _flatten_non_trivial_index(df)
        assert list(out.columns) == ["x_index_index", "x", "x_index"]

    def test_with_index_as_columns_pandas_named_index(self) -> None:
        import pandas as pd

        from marimo._plugins.ui._impl.tables.pandas_table import (
            PandasTableManagerFactory,
        )

        df = pd.DataFrame({"v": [1, 2]}, index=pd.Index(["a", "b"], name="k"))
        mgr = PandasTableManagerFactory.create()(df).with_index_as_columns()
        assert "k" in mgr.get_column_names()
        assert "v" in mgr.get_column_names()

    def test_with_index_as_columns_trivial_index_is_noop(self) -> None:
        import pandas as pd

        from marimo._plugins.ui._impl.tables.pandas_table import (
            PandasTableManagerFactory,
        )

        df = pd.DataFrame({"v": [1, 2]})
        mgr = PandasTableManagerFactory.create()(df).with_index_as_columns()
        assert mgr.get_column_names() == ["v"]

    @pytest.mark.skipif(
        not DependencyManager.numpy.has(), reason="numpy not installed"
    )
    def test_infs(self) -> None:
        import numpy as np

        df = pd.DataFrame(
            {
                "A": [
                    float("inf"),
                    float("-inf"),
                    np.inf,
                    -np.inf,
                ]
            }
        )
        json_data = self.factory_create_json_from_df(df)
        expected = [
            {"A": "inf"},
            {"A": "-inf"},
            {"A": "inf"},
            {"A": "-inf"},
        ]
        assert_rows_equal_with_nan(json_data, expected)

    @pytest.mark.skipif(
        not DependencyManager.numpy.has(), reason="numpy not installed"
    )
    def test_nans(self) -> None:
        import numpy as np

        df = pd.DataFrame({"A": [float("nan"), np.nan, pd.NaT, pd.NA, None]})
        json_data = self.factory_create_json_from_df(df)
        expected = [
            {"A": nan},
            {"A": nan},
            {"A": "NaT"},
            {"A": None},  # pd.NA is treated as None
            {"A": None},
        ]
        assert_rows_equal_with_nan(json_data, expected)

    def test_to_json_multi_col_index(self) -> None:
        cols = pd.MultiIndex.from_arrays(
            [["basic_amt"] * 2, ["NSW", "QLD"]], names=[None, "Faculty"]
        )
        idx = pd.Index(["All", "Full"])
        data = pd.DataFrame([(1, 1), (0, 1)], index=idx, columns=cols)

        json_data = self.factory_create_json_from_df(data)
        assert json_data == [
            {"Index0": "All", "basic_amt,NSW": 1, "basic_amt,QLD": 1},
            {"Index0": "Full", "basic_amt,NSW": 0, "basic_amt,QLD": 1},
        ]

    def test_complex_data_field_types(self) -> None:
        complex_data = self.get_complex_data()
        field_types = complex_data.get_field_types()
        snapshot(
            "pandas.field_types.json",
            _normalize_pandas_dtypes(json.dumps(field_types)),
        )

    def test_select_rows(self) -> None:
        indices = [0, 2]
        selected_manager = self.manager.select_rows(indices)
        expected_data = self.data.iloc[indices]
        assert_frame_equal(selected_manager.data, expected_data)

    def test_select_rows_empty(self) -> None:
        selected_manager = self.manager.select_rows([])
        assert selected_manager.data.shape == (0, 6)

    def test_select_columns(self) -> None:
        columns = ["A", "C"]
        selected_manager = self.manager.select_columns(columns)
        expected_data = self.data[columns]
        assert_frame_equal(selected_manager.data, expected_data)

    def test_drop_columns(self) -> None:
        columns = ["C"]
        dropped_manager = self.manager.drop_columns(columns)
        expected_data = self.data.drop(columns, axis=1)
        assert_frame_equal(dropped_manager.data, expected_data)

    def test_get_row_headers(self) -> None:
        expected_headers = []
        assert self.manager.get_row_headers() == expected_headers

    def test_get_row_headers_date_index(self) -> None:
        data = pd.DataFrame(
            {
                "A": [1, 2, 3],
                "B": [4, 5, 6],
                "C": [7, 8, 9],
            },
            index=pd.to_datetime(["2021-01-01", "2021-06-01", "2021-09-01"]),
        )
        manager = self.factory.create()(data)
        assert manager.get_row_headers() in [
            # pandas 2.x
            [("Index0", ("datetime", "datetime64[ns]"))],
            # pandas 3.x
            [("Index0", ("datetime", "datetime64[us]"))],
        ]

    def test_get_row_headers_timedelta_index(self) -> None:
        data = pd.DataFrame(
            {
                "A": [1, 2, 3],
                "B": [4, 5, 6],
                "C": [7, 8, 9],
            },
            index=pd.to_timedelta(["1 days", "2 days", "3 days"]),
        )
        manager = self.factory.create()(data)
        assert manager.get_row_headers() in [
            # pandas 2.x
            [("Index0", ("string", "timedelta64[ns]"))],
            # pandas 3.x
            [("Index0", ("string", "timedelta64[us]"))],
        ]

    def test_get_row_headers_multi_index(self) -> None:
        data = pd.DataFrame(
            {
                "A": [1, 2, 3],
                "B": [4, 5, 6],
                "C": [7, 8, 9],
            },
            index=pd.MultiIndex.from_tuples(
                [("a", 1), ("b", 2), ("c", 3)], names=["X", "Y"]
            ),
        )
        manager = self.factory.create()(data)
        assert manager.get_row_headers() in [
            # pandas 2.x
            [("X", ("string", "object")), ("Y", ("integer", "int64"))],
            # pandas 3.x
            [("X", ("string", "str")), ("Y", ("integer", "int64"))],
        ]

    def test_get_row_headers_index_column_name_conflict(self) -> None:
        data = pd.DataFrame(
            {"ID_SOMETHING": [1, 2], "ID_DATE": [3, 4]},
            index=pd.Index(["2026-04-01", "2026-04-02"], name="ID_DATE"),
        )
        manager = self.factory.create()(data)
        headers = manager.get_row_headers()
        # Index renamed to avoid collision with column of the same name
        header_names = [h[0] for h in headers]
        assert header_names == ["ID_DATE_index"]

    def test_get_row_headers_multi_index_partial_conflict(self) -> None:
        data = pd.DataFrame(
            {"x": [1, 2, 3], "y": [4, 5, 6]},
            index=pd.MultiIndex.from_tuples(
                [(1, 4), (2, 5), (3, 6)], names=["x", "z"]
            ),
        )
        manager = self.factory.create()(data)
        headers = manager.get_row_headers()
        # Only the conflicting level is renamed
        header_names = [h[0] for h in headers]
        assert header_names == ["x_index", "z"]

    def test_get_row_headers_no_conflict(self) -> None:
        data = pd.DataFrame(
            {"A": [1, 2, 3]},
            index=pd.Index(["a", "b", "c"], name="idx"),
        )
        manager = self.factory.create()(data)
        headers = manager.get_row_headers()
        header_names = [h[0] for h in headers]
        assert header_names == ["idx"]

    def test_get_row_headers_unnamed_multi_index(self) -> None:
        data = pd.DataFrame(
            {"A": [1, 2, 3]},
            index=pd.MultiIndex.from_tuples([("a", 1), ("b", 2), ("c", 3)]),
        )
        manager = self.factory.create()(data)
        header_names = [h[0] for h in manager.get_row_headers()]
        assert header_names == ["Index0", "Index1"]

    def test_get_row_headers_synthetic_name_conflict(self) -> None:
        data = pd.DataFrame(
            {"Index0": [1, 2]},
            index=pd.Index(["a", "b"]),
        )
        manager = self.factory.create()(data)
        header_names = [h[0] for h in manager.get_row_headers()]
        assert header_names == ["Index0_index"]

    def test_row_headers_match_flattened_columns(self) -> None:
        # The offered chart fields (row headers) must line up with the
        # serialized chart-data columns; both go through _index_level_names.
        from marimo._plugins.ui._impl.tables.pandas_table import (
            _flatten_non_trivial_index,
        )

        data = pd.DataFrame(
            {"v": [1, 2]},
            index=pd.MultiIndex.from_tuples(
                [("a", 1), ("b", 2)], names=["k", None]
            ),
        )
        manager = self.factory.create()(data)
        header_names = [h[0] for h in manager.get_row_headers()]
        flattened = list(_flatten_non_trivial_index(data).columns)
        assert header_names == ["k", "Index0"]
        assert flattened[: len(header_names)] == header_names

    def test_is_type(self) -> None:
        assert self.manager.is_type(self.data)
        assert not self.manager.is_type("not a dataframe")

    def test_get_field_types(self) -> None:
        field_types = self.manager.get_field_types()
        assert field_types in [
            # pandas 2.x
            [
                ("A", ("integer", "int64")),
                ("B", ("string", "object")),
                ("C", ("number", "float64")),
                ("D", ("boolean", "bool")),
                ("E", ("datetime", "datetime64[ns]")),
                ("F", ("string", "object")),
            ],
            # pandas 3.x (strings become "str", datetime becomes [us])
            # F stays "object" because it contains lists, not strings
            [
                ("A", ("integer", "int64")),
                ("B", ("string", "str")),
                ("C", ("number", "float64")),
                ("D", ("boolean", "bool")),
                ("E", ("datetime", "datetime64[us]")),
                ("F", ("string", "object")),
            ],
        ]

        complex_data = pd.DataFrame(
            {
                "A": [1, 2, 3],
                "B": ["a", "b", "c"],
                "C": [1.0, 2.0, 3.0],
                "D": [True, False, True],
                "E": [1 + 2j, 3 + 4j, 5 + 6j],
                "F": [None, None, None],
                "G": [{1, 2}, {3, 4}, {5, 6}],
                "H": [
                    pd.Timestamp("2021-01-01"),
                    pd.Timestamp("2021-01-02"),
                    pd.Timestamp("2021-01-03"),
                ],
                "I": [
                    pd.Timedelta("1 days"),
                    pd.Timedelta("2 days"),
                    pd.Timedelta("3 days"),
                ],
                "J": [
                    pd.Interval(left=0, right=5),
                    pd.Interval(left=5, right=10),
                    pd.Interval(left=10, right=15),
                ],
            }
        )
        complex_field_types = self.factory.create()(
            complex_data
        ).get_field_types()
        assert complex_field_types in [
            # pandas 2.x
            [
                ("A", ("integer", "int64")),
                ("B", ("string", "object")),
                ("C", ("number", "float64")),
                ("D", ("boolean", "bool")),
                ("E", ("unknown", "complex128")),
                ("F", ("string", "object")),
                ("G", ("string", "object")),
                ("H", ("datetime", "datetime64[ns]")),
                ("I", ("string", "timedelta64[ns]")),
                ("J", ("string", "interval[int64, right]")),
            ],
            # pandas 3.x (strings become "str", datetime/timedelta become [us])
            # F (None), G (sets) stay "object"
            [
                ("A", ("integer", "int64")),
                ("B", ("string", "str")),
                ("C", ("number", "float64")),
                ("D", ("boolean", "bool")),
                ("E", ("unknown", "complex128")),
                ("F", ("string", "object")),
                ("G", ("string", "object")),
                ("H", ("datetime", "datetime64[us]")),
                ("I", ("string", "timedelta64[us]")),
                ("J", ("string", "interval[int64, right]")),
            ],
        ]

    # pandas 3 emits Pandas4Warning here (select_dtypes(include=["object"])
    # also picks up the new "str" dtype, for back-compat with pandas 2).
    # Suppress by message so this filter is a no-op on pandas 2, where
    # neither the "str" dtype nor Pandas4Warning exists. Necessary because
    # xdist's unserialize_warning_message fails to import pandas in the
    # controller on CI and the receiver thread treats that as a fatal
    # BaseException, killing the worker and cascading into hundreds of
    # fake failures.
    # TODO: fix xdist upstream — workermanage.py:462 should not tear down
    # the session when warning deserialization fails; wrap just the
    # unserialize call and fall back to a generic Warning.
    @pytest.mark.filterwarnings(
        "ignore:For backward compatibility, 'str' dtypes are included"
    )
    def test_get_field_types_nullables(self) -> None:
        data = pd.DataFrame(
            {
                "A": [1.0, 2.0, 3.0],
                "B": ["a", "b", "c"],
            }
        )
        float64_cols = data.select_dtypes(include="float64").columns
        data[float64_cols] = data[float64_cols].astype("Float64")
        object_cols = data.select_dtypes(include=["object"]).columns
        data[object_cols] = data[object_cols].astype("string")

        manager = self.factory.create()(data)
        field_types = manager.get_field_types()
        assert field_types == [
            ("A", ("number", "Float64")),
            ("B", ("string", "string")),
        ]

    def test_get_field_types_str_dtype(self) -> None:
        # Test for pandas 3.0's new "str" dtype (issue #8093)
        # In pandas 3.0, dtype="str" is the new default for string columns
        # This test ensures we correctly identify "str" dtype as "string" field type
        data = pd.DataFrame(
            {
                "A": pd.array(["a", "b", "c"], dtype="str"),
                "B": pd.array(
                    ["x", "y", "z"], dtype="string"
                ),  # older StringDtype
            }
        )

        manager = self.factory.create()(data)
        field_types = manager.get_field_types()

        # Both "str" and "string" dtypes should map to "string" field type
        assert field_types[0][0] == "A"
        assert (
            field_types[0][1][0] == "string"
        )  # field type should be "string"
        assert field_types[1][0] == "B"
        assert (
            field_types[1][1][0] == "string"
        )  # field type should be "string"

    def test_get_unique_column_values_str_dtype(self) -> None:
        # Test that unique values work correctly with pandas 3.0's "str" dtype
        data = pd.DataFrame(
            {
                "A": pd.array(["a", "b", "c", "a"], dtype="str"),
            }
        )
        manager = self.factory.create()(data)
        unique_values = manager.get_unique_column_values("A")

        # Should return Python strings, not pandas StringArray elements
        assert set(unique_values) == {"a", "b", "c"}
        assert all(isinstance(v, str) for v in unique_values)

    @pytest.mark.xfail(
        reason="Narwhals (wrapped pandas) doesn't support duplicate columns",
    )
    def test_get_fields_types_duplicate_columns(self) -> None:
        # Different types
        data = pd.DataFrame(
            {
                "A": [1, 2, 3],
                "B": ["a", "b", "c"],
            }
        )
        data = data.rename(columns={"A": "B"})
        expected_field_types = [
            ("B", ("string", "object")),
        ]
        assert (
            self.factory.create()(data).get_field_types()
            == expected_field_types
        )

        # Both strings
        data = pd.DataFrame(
            {
                "A": ["a", "b", "c"],
                "B": ["d", "e", "f"],
            }
        )
        data = data.rename(columns={"A": "B"})
        expected_field_types = [
            ("B", ("string", "object")),
        ]
        assert (
            self.factory.create()(data).get_field_types()
            == expected_field_types
        )

        # Both integers
        data = pd.DataFrame(
            {
                "A": [1, 2, 3],
                "B": [4, 5, 6],
            }
        )
        data = data.rename(columns={"A": "B"})
        expected_field_types = [
            ("B", ("string", "object")),
        ]
        assert (
            self.factory.create()(data).get_field_types()
            == expected_field_types
        )

    def test_limit(self) -> None:
        limit = 2
        limited_manager = self.manager.take(limit, 0)
        expected_data = self.data.head(limit)
        assert_frame_equal(limited_manager.data, expected_data)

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
        assert len(self.manager.take(10, 10).data) == 0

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
            median=2,
            std=1.0,
            true=None,
            false=None,
            p5=1,
            p25=1,
            p75=3,
            p95=3,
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
            unique=3,
            min=1.0,
            max=3.0,
            mean=2.0,
            median=2.0,
            std=1.0,
            true=None,
            false=None,
            p5=1.0,
            p25=1.0,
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

    def test_summary_date(self) -> None:
        column = "E"
        summary = self.manager.get_stats(column)

        assert summary == ColumnStats(
            total=3,
            nulls=0,
            unique=None,
            min=pd.Timestamp("2021-01-01 00:00:00"),
            max=pd.Timestamp("2021-01-03 00:00:00"),
            mean=pd.Timestamp("2021-01-02 00:00:00"),
            median=pd.Timestamp("2021-01-02 00:00:00"),
            std=None,
            true=None,
            false=None,
            p5=pd.Timestamp("2021-01-01 00:00:00"),
            p25=pd.Timestamp("2021-01-01 00:00:00"),
            p75=pd.Timestamp("2021-01-03 00:00:00"),
            p95=pd.Timestamp("2021-01-03 00:00:00"),
        )

    def test_summary_list(self) -> None:
        column = "F"
        summary = self.manager.get_stats(column)
        assert summary == ColumnStats(
            total=3,
            nulls=0,
        )

    def test_summary_does_fail_on_each_column(self) -> None:
        complex_data = self.get_complex_data()
        for column in complex_data.get_column_names():
            assert complex_data.get_stats(column) is not None

    def test_sort_values(self) -> None:
        sorted_df = self.manager.sort_values(
            [SortArgs(by="A", descending=True)]
        ).data
        expected_df = self.data.sort_values("A", ascending=False)
        assert_frame_equal(sorted_df, expected_df)

    def test_sort_values_with_index(self) -> None:
        data = pd.DataFrame(
            {
                "A": [1, 3, 2],
            },
            index=[1, 3, 2],
        )
        data.index.name = "index"
        manager = self.factory.create()(data)
        sorted_df = manager.sort_values(
            [SortArgs(by="A", descending=True)]
        ).data
        assert sorted_df.to_native().index.tolist() == [3, 2, 1]

    def test_get_unique_column_values(self) -> None:
        column = "B"
        assert self.manager.get_unique_column_values(column) == [
            "a",
            "b",
            " b",
        ]

    def test_search(self) -> None:
        df = pd.DataFrame(
            {
                "A": [1, 2, 3],
                "B": ["foo", "bar", "baz"],
                "C": [True, False, True],
                "D": [["zz", "yyy"], [], []],
                "E": [1.1, 2.2, 3.3],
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
        assert manager.search("yyy").get_num_rows() == 0
        assert manager.search("y").get_num_rows() == 0

    def test_search_string_column_with_nulls(self) -> None:
        """
        Test that string columns with null values can be searched after casting.
        """
        df = pd.DataFrame(
            {"name": [float("nan")] * 4 + ["Alice"]},
        )
        manager = self.factory.create()(df)

        # Search without raising errors
        assert manager.search("alice").get_num_rows() == 1
        assert manager.search("bob").get_num_rows() == 0
        # In pandas 2.x (object dtype), NaN values cast to the string "nan"
        # and are matched. In pandas 3.x (StringDtype), NaN becomes pd.NA
        # which stays null after cast and doesn't match "nan".
        nan_count = manager.search("nan").get_num_rows()
        assert nan_count in (0, 4)

    def test_search_with_index_columns(self) -> None:
        """
        Test that search works on index columns (e.g., from value_counts()).
        See: https://github.com/marimo-team/marimo/issues/7945
        """
        # Test with value_counts() - the exact case from the issue
        df = pd.DataFrame({"name": ["Alice", "Bob", "Alice", "Charlie"]})
        value_counts_df = df["name"].value_counts().to_frame()
        manager = self.factory.create()(value_counts_df)

        # Search should find values in the index
        assert manager.search("Alice").get_num_rows() == 1
        assert manager.search("Bob").get_num_rows() == 1
        assert manager.search("Dave").get_num_rows() == 0
        # Case insensitive
        assert manager.search("alice").get_num_rows() == 1
        # Partial match
        assert manager.search("li").get_num_rows() == 2  # Alice and Charlie

        # Test with a named index
        df_with_index = pd.DataFrame(
            {"value": [10, 20, 30]},
            index=pd.Index(["foo", "bars", "baz"], name="label"),
        )
        manager2 = self.factory.create()(df_with_index)
        assert manager2.search("foo").get_num_rows() == 1
        assert manager2.search("b").get_num_rows() == 2  # bar and baz

        # Test with MultiIndex
        df_multi = pd.DataFrame(
            {"value": [1, 2, 3, 4]},
            index=pd.MultiIndex.from_tuples(
                [("A", "x"), ("A", "y"), ("B", "x"), ("B", "y")],
                names=["letter", "symbol"],
            ),
        )
        manager3 = self.factory.create()(df_multi)
        assert manager3.search("A").get_num_rows() == 2
        assert manager3.search("x").get_num_rows() == 2

    def test_search_preserves_index_structure(self) -> None:
        """
        Test that search preserves the index structure of the DataFrame.
        The result should have the same index type and names as the original.
        """
        # Test with unnamed string index
        df_unnamed = pd.DataFrame(
            {"value": [10, 20, 30]},
            index=pd.Index(["foo", "bars", "bare"]),
        )
        manager = self.factory.create()(df_unnamed)
        result = manager.search("bar")
        result_df = nw.to_native(result.data)

        # Index should be preserved (not converted to a column)
        expected = pd.DataFrame(
            {"value": [20, 30]},
            index=pd.Index(["bars", "bare"]),
        )
        assert_frame_equal(result_df, expected)

    def test_search_preserves_named_index(self) -> None:
        """
        Test that search preserves named index.
        """
        df_named = pd.DataFrame(
            {"value": [10, 20, 30]},
            index=pd.Index(["foo", "bars", "bare"], name="label"),
        )
        manager = self.factory.create()(df_named)
        result = manager.search("bar")
        result_df = nw.to_native(result.data)

        # Index name should be preserved
        expected = pd.DataFrame(
            {"value": [20, 30]},
            index=pd.Index(["bars", "bare"], name="label"),
        )
        assert_frame_equal(result_df, expected)

    def test_search_preserves_multiindex(self) -> None:
        """
        Test that search preserves MultiIndex structure.
        """
        df_multi = pd.DataFrame(
            {"value": [1, 2, 3, 4]},
            index=pd.MultiIndex.from_tuples(
                [("A", "x"), ("A", "y"), ("B", "x"), ("B", "y")],
                names=["letter", "symbol"],
            ),
        )
        manager = self.factory.create()(df_multi)
        result = manager.search("A")
        result_df = nw.to_native(result.data)

        # MultiIndex should be preserved
        expected = pd.DataFrame(
            {"value": [1, 2]},
            index=pd.MultiIndex.from_tuples(
                [("A", "x"), ("A", "y")],
                names=["letter", "symbol"],
            ),
        )
        assert_frame_equal(result_df, expected)

    def test_search_preserves_unnamed_multiindex(self) -> None:
        """
        Test that search preserves unnamed MultiIndex structure.
        """
        df_multi_unnamed = pd.DataFrame(
            {"value": [1, 2, 3, 4]},
            index=pd.MultiIndex.from_tuples(
                [("A", "x"), ("A", "y"), ("B", "x"), ("B", "y")],
            ),
        )
        manager = self.factory.create()(df_multi_unnamed)
        result = manager.search("B")
        result_df = nw.to_native(result.data)

        # MultiIndex should be preserved with None names
        expected = pd.DataFrame(
            {"value": [3, 4]},
            index=pd.MultiIndex.from_tuples(
                [("B", "x"), ("B", "y")],
            ),
        )
        assert_frame_equal(result_df, expected)

    def test_search_preserves_datetime_index(self) -> None:
        """
        Test that search preserves DatetimeIndex.
        """
        df_datetime = pd.DataFrame(
            {"value": ["jan", "feb", "march"]},
            index=pd.to_datetime(["2021-01-01", "2021-02-01", "2021-03-01"]),
        )
        manager = self.factory.create()(df_datetime)
        result = manager.search("jan")
        result_df = nw.to_native(result.data)

        # DatetimeIndex should be preserved
        expected = pd.DataFrame(
            {"value": ["jan"]},
            index=pd.to_datetime(["2021-01-01"]),
        )
        assert_frame_equal(result_df, expected)

    def test_search_with_trivial_index_no_change(self) -> None:
        """
        Test that search with trivial RangeIndex doesn't add extra columns.
        """
        df_trivial = pd.DataFrame(
            {"A": [1, 2, 3], "B": ["foo", "bars", "bare"]},
        )
        manager = self.factory.create()(df_trivial)
        result = manager.search("bar")
        result_df = nw.to_native(result.data)

        # Should have no named index, no extra columns
        # Note: filtering preserves original row indices (1, 2) not (0, 1)
        expected = pd.DataFrame(
            {"A": [2, 3], "B": ["bars", "bare"]},
            index=pd.Index([1, 2]),
        )
        assert_frame_equal(result_df, expected)

    def test_search_preserves_integer_index(self) -> None:
        """
        Test that search preserves integer index (non-RangeIndex).
        This tests the case where index values are integers but not a RangeIndex.
        """
        df_int_index = pd.DataFrame(
            {"value": ["foo", "bars", "bare"]},
            index=pd.Index([100, 200, 300]),
        )
        manager = self.factory.create()(df_int_index)
        result = manager.search("bar")
        result_df = nw.to_native(result.data)

        expected = pd.DataFrame(
            {"value": ["bars", "bare"]},
            index=pd.Index([200, 300]),
        )
        assert_frame_equal(result_df, expected)

    def test_search_preserves_multiindex_with_integer_level_names(
        self,
    ) -> None:
        """
        Test that search works with MultiIndex that has integer level names.
        This tests the bug where non-string column names cause set_index to fail.

        When reset_index() creates columns from index levels, unnamed levels get
        default names like 'level_0', 'level_1'. But if the index had non-string
        names (e.g., integers), those become column names. The
        _handle_non_string_column_names method converts these to strings,
        but we need to use the converted names when restoring the index.
        """
        # Create a DataFrame with integer column names that will be used as index
        df = pd.DataFrame(
            {
                0: ["A", "A", "B", "B"],
                1: ["x", "y", "x", "y"],
                "value": [1, 2, 3, 4],
            }
        )
        df = df.set_index([0, 1])
        manager = self.factory.create()(df)
        result = manager.search("A")
        result_df = nw.to_native(result.data)

        expected = pd.DataFrame(
            {"value": [1, 2]},
            index=pd.MultiIndex.from_tuples(
                [("A", "x"), ("A", "y")],
                names=[0, 1],
            ),
        )
        assert_frame_equal(result_df, expected)

    def test_apply_formatting_does_not_modify_original_data(self) -> None:
        original_data = self.data.copy()
        format_mapping = {
            "A": lambda x: x * 2,
            "B": lambda x: x.upper(),
        }
        assert self.manager.apply_formatting(format_mapping).data is not None
        assert_frame_equal(self.manager.data, original_data)

    def test_apply_formatting(self) -> None:
        format_mapping: FormatMapping = {
            "A": lambda x: x * 2,
            "B": lambda x: x.upper(),
            "C": lambda x: f"{x:.2f}",
            "D": lambda x: not x,
            "E": lambda x: x.strftime("%Y-%m-%d"),
        }

        formatted_data = self.manager.apply_formatting(format_mapping).data
        expected_data = pd.DataFrame(
            {
                "A": [2, 4, 6],
                "B": ["A", "B", " B"],
                "C": ["1.00", "2.00", "3.00"],
                "D": [False, True, False],
                "E": ["2021-01-01", "2021-01-02", "2021-01-03"],
                "F": [
                    [1, 2, 3],
                    [4, 5, 6],
                    [7, 8, 9],
                ],  # No formatting applied
            }
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_apply_formatting_with_empty_dataframe(self) -> None:
        empty_data = pd.DataFrame()
        manager = self.factory.create()(empty_data)

        format_mapping: FormatMapping = {
            "A": lambda x: x * 2,
        }

        formatted_data = manager.apply_formatting(format_mapping).data
        assert_frame_equal(formatted_data, empty_data)

    def test_apply_formatting_partial(self) -> None:
        format_mapping: FormatMapping = {
            "A": lambda x: x * 2,
        }

        formatted_data = self.manager.apply_formatting(format_mapping).data
        expected_data = pd.DataFrame(
            {
                "A": [2, 4, 6],
                "B": ["a", "b", " b"],
                "C": [1.0, 2.0, 3.0],
                "D": [True, False, True],
                "E": [
                    datetime.datetime(2021, 1, 1),
                    datetime.datetime(2021, 1, 2),
                    datetime.datetime(2021, 1, 3),
                ],
                "F": [[1, 2, 3], [4, 5, 6], [7, 8, 9]],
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
        data_with_nan = self.data.copy()
        data_with_nan.loc[1, "A"] = None
        manager_with_nan = self.factory.create()(data_with_nan)

        format_mapping: FormatMapping = {
            "A": lambda x: x * 2 if pd.notna(x) else x,
        }

        formatted_data = manager_with_nan.apply_formatting(format_mapping).data
        expected_data = data_with_nan.copy()
        expected_data["A"] = [2, None, 6]
        assert_frame_equal(formatted_data, expected_data)

    def test_apply_formatting_with_mixed_types(self) -> None:
        data = pd.DataFrame(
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
                "G": [None, "text", 3.14],
            }
        )
        manager = self.factory.create()(data)

        format_mapping: FormatMapping = {
            "A": lambda x: x * 2,
            "B": lambda x: x.upper(),
            "C": lambda x: f"{x:.2f}",
            "D": lambda x: not x,
            "E": lambda x: x.strftime("%Y-%m-%d"),
            "G": str,
        }

        formatted_data = manager.apply_formatting(format_mapping).data
        expected_data = pd.DataFrame(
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
                "G": ["None", "text", "3.14"],
            }
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_apply_formatting_with_multi_index(self) -> None:
        data = pd.DataFrame(
            {
                "A": [1, 2, 3],
                "B": ["a", "b", "c"],
            },
            index=pd.MultiIndex.from_tuples(
                [("x", 1), ("y", 2), ("z", 3)], names=["X", "Y"]
            ),
        )
        manager = self.factory.create()(data)

        format_mapping: FormatMapping = {
            "A": lambda x: x * 2,
            "B": lambda x: x.upper(),
        }

        formatted_data = manager.apply_formatting(format_mapping).data
        expected_data = pd.DataFrame(
            {
                "A": [2, 4, 6],
                "B": ["A", "B", "C"],
            },
            index=pd.MultiIndex.from_tuples(
                [("x", 1), ("y", 2), ("z", 3)], names=["X", "Y"]
            ),
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_apply_formatting_with_categorical_data(self) -> None:
        data = pd.DataFrame(
            {
                "A": pd.Categorical(["a", "b", "a"]),
                "B": [1, 2, 3],
            }
        )
        manager = self.factory.create()(data)

        format_mapping: FormatMapping = {
            "A": lambda x: x.upper(),
            "B": lambda x: x * 2,
        }

        formatted_data = manager.apply_formatting(format_mapping).data
        expected_data = pd.DataFrame(
            {
                "A": pd.Categorical(["A", "B", "A"]),
                "B": [2, 4, 6],
            }
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_apply_formatting_with_datetime_index(self) -> None:
        data = pd.DataFrame(
            {
                "A": [1, 2, 3],
                "B": ["a", "b", "c"],
            },
            index=pd.to_datetime(["2021-01-01", "2021-01-02", "2021-01-03"]),
        )
        manager = self.factory.create()(data)

        format_mapping: FormatMapping = {
            "A": lambda x: x * 2,
            "B": lambda x: x.upper(),
        }

        formatted_data = manager.apply_formatting(format_mapping).data
        expected_data = pd.DataFrame(
            {
                "A": [2, 4, 6],
                "B": ["A", "B", "C"],
            },
            index=pd.to_datetime(["2021-01-01", "2021-01-02", "2021-01-03"]),
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_apply_formatting_with_complex_data(self) -> None:
        data = pd.DataFrame(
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
                "G": [None, "text", 3.14],
                "H": [1 + 2j, 3 + 4j, 5 + 6j],
            }
        )
        manager = self.factory.create()(data)

        format_mapping: FormatMapping = {
            "A": lambda x: x * 2,
            "B": lambda x: x.upper(),
            "C": lambda x: f"{x:.2f}",
            "D": lambda x: not x,
            "E": lambda x: x.strftime("%Y-%m-%d"),
            "G": str,
            "H": abs,
        }

        formatted_data = manager.apply_formatting(format_mapping).data
        expected_data = pd.DataFrame(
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
                "G": ["None", "text", "3.14"],
                "H": [2.23606797749979, 5.0, 7.810249675906654],
            }
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_apply_formatting_with_none_values(self) -> None:
        data = pd.DataFrame(
            {
                "A": [1, None, 3],
                "B": [None, "text", None],
                "C": [1.0, 2.0, None],
            }
        )
        manager = self.factory.create()(data)

        format_mapping: FormatMapping = {
            "A": lambda x: "N/A" if pd.isna(x) else x * 2,
            "B": lambda x: "Missing" if pd.isna(x) else x.upper(),
            "C": lambda x: "---" if pd.isna(x) else f"{x:.2f}",
        }

        formatted_data = manager.apply_formatting(format_mapping).data
        expected_data = pd.DataFrame(
            {
                "A": [2, "N/A", 6],
                "B": ["Missing", "TEXT", "Missing"],
                "C": ["1.00", "2.00", "---"],
            }
        )
        assert_frame_equal(formatted_data, expected_data)

    def test_empty_dataframe(self) -> None:
        empty_df = pd.DataFrame()
        empty_manager = self.factory.create()(empty_df)
        assert empty_manager.get_num_rows() == 0
        assert empty_manager.get_num_columns() == 0
        assert empty_manager.get_column_names() == []
        assert empty_manager.get_field_types() == []

    def test_dataframe_with_all_null_column(self) -> None:
        df = pd.DataFrame({"A": [1, 2, 3], "B": [None, None, None]})
        manager = self.factory.create()(df)
        summary = manager.get_stats("B")
        assert summary.nulls == 3
        assert summary.total == 3
        assert summary.unique == 1

    def test_dataframe_with_mixed_types(self) -> None:
        df = pd.DataFrame({"A": [1, "two", 3.0, True]})
        manager = self.factory.create()(df)
        assert manager.get_field_type("A") == ("string", "object")

    def test_search_treats_query_as_literal(self) -> None:
        df = pd.DataFrame(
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

    def test_sort_values_with_nulls(self) -> None:
        df = pd.DataFrame({"A": [3, 1, None, 2]})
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

    def test_sort_values_with_mixed_types(self) -> None:
        """Sorting a column with mixed types (int, str, float, bool, None)
        should not raise, falling back to string comparison."""
        df = pd.DataFrame(
            {
                "mixed": [42, "hello", 3.14, True, None, "world", 7],
                "normal": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0],
            }
        )
        manager = self.factory.create()(df)

        # descending
        sorted_manager = manager.sort_values(
            [SortArgs(by="mixed", descending=True)]
        )
        assert sorted_manager.get_num_rows() == 7
        values = sorted_manager.data["mixed"].to_list()
        assert values[-1] is None or (
            isinstance(values[-1], float) and isnan(values[-1])
        )

        # ascending
        sorted_manager = manager.sort_values(
            [SortArgs(by="mixed", descending=False)]
        )
        assert sorted_manager.get_num_rows() == 7
        values = sorted_manager.data["mixed"].to_list()
        assert values[-1] is None or (
            isinstance(values[-1], float) and isnan(values[-1])
        )

        # multi-column sort with one mixed column
        sorted_manager = manager.sort_values(
            [
                SortArgs(by="mixed", descending=False),
                SortArgs(by="normal", descending=False),
            ]
        )
        assert sorted_manager.get_num_rows() == 7

    def test_sort_values_with_decimals(self) -> None:
        from decimal import Decimal

        values = [
            Decimal("1000.00"),
            Decimal("25.00"),
            Decimal("9.50"),
            Decimal("100.00"),
            Decimal(-5),
            Decimal("1.0"),
            Decimal("1.00"),
        ]
        df = pd.DataFrame({"amount": values})
        manager = self.factory.create()(df)

        asc = manager.sort_values([SortArgs(by="amount", descending=False)])
        assert asc.data["amount"].to_list() == [
            Decimal(-5),
            Decimal("1.0"),
            Decimal("1.00"),
            Decimal("9.50"),
            Decimal("25.00"),
            Decimal("100.00"),
            Decimal("1000.00"),
        ]

        desc = manager.sort_values([SortArgs(by="amount", descending=True)])
        assert desc.data["amount"].to_list() == [
            Decimal("1000.00"),
            Decimal("100.00"),
            Decimal("25.00"),
            Decimal("9.50"),
            Decimal("1.0"),
            Decimal("1.00"),
            Decimal(-5),
        ]

        # Original DataFrame must not be mutated
        assert df["amount"].tolist() == values

    def test_sort_values_with_decimals_and_nulls(self) -> None:
        from decimal import Decimal

        import numpy as np

        df = pd.DataFrame(
            {
                "amount": [
                    Decimal("1000.00"),
                    None,
                    Decimal("25.00"),
                    Decimal("NaN"),
                    Decimal("-Infinity"),
                    np.nan,
                    Decimal("Infinity"),
                    pd.NA,
                    Decimal(-5),
                ]
            }
        )
        manager = self.factory.create()(df)

        asc = manager.sort_values([SortArgs(by="amount", descending=False)])
        asc_values = asc.data["amount"].to_list()
        assert asc_values[:5] == [
            Decimal("-Infinity"),
            Decimal(-5),
            Decimal("25.00"),
            Decimal("1000.00"),
            Decimal("Infinity"),
        ]
        assert all(pd.isna(v) for v in asc_values[5:])

        desc = manager.sort_values([SortArgs(by="amount", descending=True)])
        desc_values = desc.data["amount"].to_list()
        assert desc_values[:5] == [
            Decimal("Infinity"),
            Decimal("1000.00"),
            Decimal("25.00"),
            Decimal(-5),
            Decimal("-Infinity"),
        ]
        assert all(pd.isna(v) for v in desc_values[5:])

        # Signaling NaN should also sort numerically with sNaN placed last
        df_snan = pd.DataFrame(
            {
                "amount": [
                    Decimal(1000),
                    Decimal("sNaN"),
                    Decimal(25),
                    Decimal(-5),
                ]
            }
        )
        snan_manager = self.factory.create()(df_snan)
        snan_asc = (
            snan_manager.sort_values([SortArgs(by="amount", descending=False)])
            .data["amount"]
            .to_list()
        )
        assert snan_asc[:3] == [Decimal(-5), Decimal(25), Decimal(1000)]
        assert isinstance(snan_asc[3], Decimal)
        assert snan_asc[3].is_snan()

        snan_desc = (
            snan_manager.sort_values([SortArgs(by="amount", descending=True)])
            .data["amount"]
            .to_list()
        )
        assert snan_desc[:3] == [Decimal(1000), Decimal(25), Decimal(-5)]
        assert isinstance(snan_desc[3], Decimal)
        assert snan_desc[3].is_snan()

    def test_sort_values_with_decimals_and_mixed_multi_column(self) -> None:
        from decimal import Decimal

        df = pd.DataFrame(
            {
                "amount": [
                    Decimal("1000.00"),
                    Decimal("25.00"),
                    Decimal("25.00"),
                    Decimal("1000.00"),
                ],
                "mixed": [10, "b", 2, None],
                "meta": [{"k": 2}, {"k": 1}, {"k": 3}, None],
                "__sort_amount": [4, 3, 2, 1],
            }
        )
        manager = self.factory.create()(df)

        # Decimal + hashable mixed column in both orders
        by_amount_mixed = manager.sort_values(
            [
                SortArgs(by="amount", descending=False),
                SortArgs(by="mixed", descending=False),
            ]
        )
        assert by_amount_mixed.data["amount"].to_list() == [
            Decimal("25.00"),
            Decimal("25.00"),
            Decimal("1000.00"),
            Decimal("1000.00"),
        ]

        by_mixed_amount = manager.sort_values(
            [
                SortArgs(by="mixed", descending=False),
                SortArgs(by="amount", descending=False),
            ]
        )
        assert by_mixed_amount.data["mixed"].to_list()[-1] is None

        # Decimal + unhashable dict column: Decimal must still sort numerically
        by_amount_meta = manager.sort_values(
            [
                SortArgs(by="amount", descending=False),
                SortArgs(by="meta", descending=False),
            ]
        )
        assert by_amount_meta.data["amount"].to_list() == [
            Decimal("25.00"),
            Decimal("25.00"),
            Decimal("1000.00"),
            Decimal("1000.00"),
        ]
        assert by_amount_meta.data["meta"].to_list() == [
            {"k": 1},
            {"k": 3},
            {"k": 2},
            None,
        ]
        assert "__sort_amount" in by_amount_meta.get_column_names()

        by_meta_amount = manager.sort_values(
            [
                SortArgs(by="meta", descending=False),
                SortArgs(by="amount", descending=False),
            ]
        )
        assert by_meta_amount.data["meta"].to_list() == [
            {"k": 1},
            {"k": 2},
            {"k": 3},
            None,
        ]

        # Ties in an unorderable column still break numerically on Decimal
        df_ties = pd.DataFrame(
            {
                "meta": [{"k": 1}, {"k": 1}, {"k": 2}, {"k": 2}],
                "amount": [
                    Decimal("1000.00"),
                    Decimal("25.00"),
                    Decimal("100.00"),
                    Decimal("9.50"),
                ],
            }
        )
        ties_sorted = self.factory.create()(df_ties).sort_values(
            [
                SortArgs(by="meta", descending=False),
                SortArgs(by="amount", descending=False),
            ]
        )
        assert ties_sorted.data["amount"].to_list() == [
            Decimal("25.00"),
            Decimal("1000.00"),
            Decimal("9.50"),
            Decimal("100.00"),
        ]

    def test_sort_values_with_object_columns(self) -> None:
        from decimal import Decimal

        class Unorderable:
            def __init__(self, label: str) -> None:
                self.label = label

            def __str__(self) -> str:
                return self.label

        df = pd.DataFrame(
            {
                "dates": [
                    datetime.date(2025, 1, 2),
                    None,
                    datetime.date(2024, 12, 31),
                    datetime.date(2025, 1, 1),
                ],
                "dicts": [{"a": 2}, {"a": 1}, None, {"a": 3}],
                "lists": [[2, "b"], [1, "a"], None, ["x", 3]],
                "custom": [
                    Unorderable("b"),
                    Unorderable("a"),
                    None,
                    Unorderable("c"),
                ],
            }
        )
        manager = self.factory.create()(df)

        sorted_dates = (
            manager.sort_values([SortArgs(by="dates", descending=False)])
            .data["dates"]
            .to_list()
        )
        assert sorted_dates == [
            datetime.date(2024, 12, 31),
            datetime.date(2025, 1, 1),
            datetime.date(2025, 1, 2),
            None,
        ]

        for col in ("dicts", "lists", "custom"):
            for descending in (False, True):
                sorted_col = (
                    manager.sort_values(
                        [SortArgs(by=col, descending=descending)]
                    )
                    .data[col]
                    .to_list()
                )
                assert len(sorted_col) == 4
                assert sorted_col[-1] is None

        # Top-level sNaN mixed with containers holding sNaN falls back cleanly
        df_nested_snan = pd.DataFrame(
            {
                "x": [
                    (Decimal("sNaN"), 1),
                    (Decimal("1"), 2),
                    Decimal("sNaN"),
                ]
            }
        )
        nested_sorted = (
            self.factory.create()(df_nested_snan)
            .sort_values([SortArgs(by="x", descending=False)])
            .data["x"]
            .to_list()
        )
        assert len(nested_sorted) == 3
        assert isinstance(nested_sorted[-1], Decimal)
        assert nested_sorted[-1].is_snan()

    def test_dataframe_with_multiindex(self) -> None:
        df = pd.DataFrame(
            {"A": [1, 2, 3, 4], "B": [5, 6, 7, 8]},
            index=[["a", "a", "b", "b"], [1, 2, 1, 2]],
        )
        manager = self.factory.create()(df)
        assert manager.get_row_headers() in [
            # pandas 2.x
            [
                ("Index0", ("string", "object")),
                ("Index1", ("integer", "int64")),
            ],
            # pandas 3.x
            [
                ("Index0", ("string", "str")),
                ("Index1", ("integer", "int64")),
            ],
        ]
        assert manager.get_num_rows() == 4

    def test_get_field_types_with_datetime(self):
        import pandas as pd

        data = pd.DataFrame(
            {
                "date_col": [
                    datetime.date(2021, 1, 1),
                    datetime.date(2021, 1, 2),
                    datetime.date(2021, 1, 3),
                ],
                "datetime_col": [
                    datetime.datetime(2021, 1, 1),
                    datetime.datetime(2021, 1, 2),
                    datetime.datetime(2021, 1, 3),
                ],
                "time_col": [
                    datetime.time(1, 2, 3),
                    datetime.time(4, 5, 6),
                    datetime.time(7, 8, 9),
                ],
                "datetime_tz_col": [
                    datetime.datetime(2021, 1, 1, tzinfo=datetime.UTC),
                    datetime.datetime(2021, 1, 2, tzinfo=datetime.UTC),
                    datetime.datetime(2021, 1, 3, tzinfo=datetime.UTC),
                ],
            }
        )
        manager = self.factory.create()(data)

        assert manager.get_field_type("date_col") in [
            ("string", "object"),  # pandas 2.x
            ("string", "str"),  # pandas 3.x
        ]
        assert manager.get_field_type("datetime_col") in [
            ("datetime", "datetime64[ns]"),  # pandas 2.x
            ("datetime", "datetime64[us]"),  # pandas 3.x
        ]
        assert manager.get_field_type("time_col") in [
            ("string", "object"),  # pandas 2.x
            ("string", "str"),  # pandas 3.x
        ]
        assert manager.get_field_type("datetime_tz_col") in [
            ("datetime", "datetime64[ns, UTC]"),  # pandas 2.x
            ("datetime", "datetime64[us, UTC]"),  # pandas 3.x
        ]

    def test_get_sample_values(self) -> None:
        df = pd.DataFrame({"A": [1, 2, 3, 4], "B": ["a", "b", "c", "d"]})
        manager = self.factory.create()(df)
        sample_values = manager.get_sample_values("A")
        assert sample_values == [1, 2, 3]
        sample_values = manager.get_sample_values("B")
        assert sample_values == ["a", "b", "c"]

    @pytest.mark.skipif(
        not DependencyManager.pillow.has(), reason="pillow not installed"
    )
    def test_get_field_types_with_pil_images(self):
        import numpy as np
        import pandas as pd
        from PIL import Image

        # Create a simple image
        img_array = np.zeros((10, 10, 3), dtype=np.uint8)
        img = Image.fromarray(img_array)

        # Create a dataframe with an image column
        data = pd.DataFrame(
            {"image_col": [img, img, img], "text_col": ["a", "b", "c"]}
        )

        manager = self.factory.create()(data)

        # PIL images should be treated as objects
        assert manager.get_field_type("image_col") == ("string", "object")
        assert manager.get_field_type("text_col") in [
            ("string", "object"),  # pandas 2.x
            ("string", "str"),  # pandas 3.x
        ]

        as_json = manager.to_json_str()
        assert "data:image/png" in as_json

    def test_to_json_bigint(self) -> None:
        import pandas as pd

        data = pd.DataFrame(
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

    def test_to_json_uuid_encoding(self) -> None:
        import uuid

        import pandas as pd

        # Create data with UUIDs that might cause UTF-8 encoding issues
        data = pd.DataFrame(
            {
                "id": [
                    uuid.UUID("00000000-0000-0000-0000-000000000000"),
                    uuid.UUID("ffffffff-ffff-ffff-ffff-ffffffffffff"),
                    uuid.UUID("123e4567-e89b-12d3-a456-426614174000"),
                ],
                "name": ["test1", "test2", "test3"],
            }
        )
        manager = self.factory.create()(data)

        # This should not raise any encoding errors
        json_data = json.loads(manager.to_json())

        # Verify the data was properly encoded
        assert len(json_data) == 3
        assert json_data[0]["id"] == "00000000-0000-0000-0000-000000000000"
        assert json_data[1]["id"] == "ffffffff-ffff-ffff-ffff-ffffffffffff"
        assert json_data[2]["id"] == "123e4567-e89b-12d3-a456-426614174000"
        assert json_data[0]["name"] == "test1"
        assert json_data[1]["name"] == "test2"
        assert json_data[2]["name"] == "test3"

    def test_to_json_series_name_conflict(self) -> None:
        import pandas as pd

        # Test case from GitHub issue #6385: Series with same name as index
        # This should not raise "ValueError: cannot insert x, already exists"
        series = pd.Series(
            data=[1, 2, 3], name="x", index=pd.Index([1, 2, 3], name="x")
        )

        # Convert to DataFrame (mimics what _show_marimo_series does)
        df = series.to_frame()
        manager = self.factory.create()(df)

        # This should not raise any errors
        json_data = json.loads(manager.to_json())

        # Verify the data structure - index should be renamed to avoid conflict
        assert len(json_data) == 3
        # The conflicting index name should be renamed with "_index" suffix
        assert "x_index" in json_data[0]
        assert "x" in json_data[0]
        # Check data values
        assert json_data[0]["x_index"] == 1
        assert json_data[0]["x"] == 1
        assert json_data[1]["x_index"] == 2
        assert json_data[1]["x"] == 2
        assert json_data[2]["x_index"] == 3
        assert json_data[2]["x"] == 3

    def test_to_json_multi_index_name_conflict(self) -> None:
        import pandas as pd

        # Test case with MultiIndex where one level conflicts with column
        df = pd.DataFrame(
            {"x": [1, 2, 3], "y": [4, 5, 6]},
            index=pd.MultiIndex.from_tuples(
                [(1, 4), (2, 5), (3, 6)], names=["x", "z"]
            ),
        )
        manager = self.factory.create()(df)

        # This should not raise any errors
        json_data = json.loads(manager.to_json())

        # Verify the data structure - conflicting index name should be renamed
        assert len(json_data) == 3
        assert "x_index" in json_data[0]  # Renamed index level
        assert "z" in json_data[0]  # Non-conflicting index level
        assert "x" in json_data[0]  # Original column
        assert "y" in json_data[0]  # Original column

    def test_handle_non_string_column_names_no_mutation(self) -> None:
        import pandas as pd

        df = pd.DataFrame(
            [[1, 2, 3], [4, 5, 6]],
            columns=pd.DatetimeIndex(
                ["2021-01-01", "2021-01-02", "2021-01-03"]
            ),
        )

        # Store the original column types
        original_columns = df.columns
        original_columns_type = type(df.columns)
        assert isinstance(original_columns, pd.DatetimeIndex)

        # Create table manager (which calls _handle_non_string_column_names)
        manager = self.factory.create()(df)

        # Verify the manager has string column names
        column_names = manager.get_column_names()
        assert all(isinstance(name, str) for name in column_names)
        assert column_names == [
            "2021-01-01 00:00:00",
            "2021-01-02 00:00:00",
            "2021-01-03 00:00:00",
        ]

        # Verify the original DataFrame was NOT mutated
        assert isinstance(df.columns, original_columns_type)
        assert isinstance(df.columns, pd.DatetimeIndex)
        assert all(isinstance(col, pd.Timestamp) for col in df.columns), (
            "Original DataFrame columns should still be Timestamps"
        )

    def test_to_json_date_objects_from_dt_date(self) -> None:
        import pandas as pd

        date_df = pd.DataFrame(
            {"dates": ["10/6/2025 14:17", "10/7/2025 14:18"]}
        )
        date_df["date_only"] = pd.to_datetime(date_df.dates).dt.date

        manager = self.factory.create()(date_df)
        json_str = manager.to_json_str()
        json_data = json.loads(json_str)

        assert json_data[0]["date_only"] == "2025-10-06"
        assert json_data[1]["date_only"] == "2025-10-07"

    @pytest.mark.xfail(reason="date_series is recognized as datetime object")
    def test_to_json_date_series_objects(self) -> None:
        import pandas as pd

        date_df = pd.DataFrame(
            {
                "date_series": pd.Series(
                    pd.date_range("2000", freq="D", periods=2)
                ),
            }
        )
        manager = self.factory.create()(date_df)
        json_str = manager.to_json_str()
        json_data = json.loads(json_str)

        assert json_data[0]["date_series"] == "2000-01-01"
        assert json_data[1]["date_series"] == "2000-01-02"

    def test_to_json_str_strict_json(self) -> None:
        import pandas as pd

        df = pd.DataFrame({"A": [1, 2, 3]})
        manager = self.factory.create()(df)
        json_str = manager.to_json_str(strict_json=True)
        assert json_str == '[{"A":1},{"A":2},{"A":3}]'

    def test_to_json_str_strict_json_with_nans(self) -> None:
        import pandas as pd

        df_with_nans_infs = pd.DataFrame(
            {"A": [1, 2, 3, float("nan"), float("inf")]}
        )
        manager = self.factory.create()(df_with_nans_infs)
        json_str = manager.to_json_str(strict_json=True)
        assert (
            json_str == '[{"A":1.0},{"A":2.0},{"A":3.0},{"A":null},{"A":null}]'
        )

    def test_to_json_str_strict_json_with_complex_data(self) -> None:
        # Ensure does not fail with complex data
        complex_data = self.get_complex_data()
        json_str = complex_data.to_json_str(strict_json=True)

        # Snapshot complex data without erroring cols
        with warnings.catch_warnings(record=True) as w:
            complex_data_strict = complex_data.drop_columns(
                ["bytes", "decimals"]
            )
            json_str_strict = complex_data_strict.to_json_str(strict_json=True)
            snapshot("pandas.download.json", json_str_strict)
            assert len(w) == 0, "Unexpected warnings raised"

    def test_handle_integer_column_names_no_mutation(self) -> None:
        import pandas as pd

        # Test with integer column names
        df = pd.DataFrame([[1, 2, 3], [4, 5, 6]], columns=[0, 1, 2])

        # Store the original column info
        original_columns_type = type(df.columns[0])
        # Note: pandas converts int to np.int64
        assert not isinstance(df.columns[0], str)

        # Create table manager
        manager = self.factory.create()(df)

        # Verify the manager has string column names
        column_names = manager.get_column_names()
        assert all(isinstance(name, str) for name in column_names)
        assert column_names == ["0", "1", "2"]

        # Verify the original DataFrame was NOT mutated
        assert isinstance(df.columns[0], original_columns_type)
        assert not any(isinstance(col, str) for col in df.columns), (
            "Original DataFrame columns should NOT be strings"
        )

    @pytest.mark.requires("geopandas")
    def test_geopandas_geometry_serialization(self) -> None:
        """Test that GeoDataFrame geometry columns serialize to readable strings.

        This test reproduces issue #7918 where geometry columns appear as
        empty dicts instead of proper WKT strings.
        """
        import geopandas as gpd  # type: ignore
        import pandas as pd

        # Create a simple GeoDataFrame with point geometries
        gdf = gpd.GeoDataFrame(
            {
                "name": ["USA", "China", "India"],
                "pop_est": [331002651, 1439323776, 1380004385],
                "geometry": [
                    gpd.points_from_xy([x], [y])[0]
                    for x, y in [(-95, 37), (105, 35), (77, 20)]
                ],
            }
        )

        # Convert to pandas DataFrame (this is what marimo does internally)
        df = pd.DataFrame(gdf)
        manager = self.factory.create()(df)

        # Convert to JSON
        json_str = manager.to_json_str()
        json_data = json.loads(json_str)

        # The geometry column should contain readable WKT strings,
        # not empty dicts or object representations
        assert len(json_data) == 3

        # Check that geometry is a string (WKT format)
        for row in json_data:
            assert "geometry" in row
            geometry_value = row["geometry"]

            # Should be a string, not a dict or empty object
            assert isinstance(geometry_value, str), (
                f"Expected geometry to be string, got {type(geometry_value)}: {geometry_value}"
            )

            # Should contain "POINT" (WKT format)
            assert "POINT" in geometry_value, (
                f"Expected geometry to contain 'POINT', got: {geometry_value}"
            )

        # Verify specific geometries
        assert "POINT (-95 37)" in json_data[0]["geometry"]
        assert "POINT (105 35)" in json_data[1]["geometry"]
        assert "POINT (77 20)" in json_data[2]["geometry"]

    @pytest.mark.requires("geopandas")
    def test_geopandas_different_geometry_types(self) -> None:
        """Test serialization of different geometry types (Point, Polygon, LineString)."""
        import geopandas as gpd  # type: ignore
        import pandas as pd
        from shapely.geometry import LineString, Point, Polygon

        # Create a GeoDataFrame with different geometry types
        gdf = gpd.GeoDataFrame(
            {
                "name": ["Point", "LineString", "Polygon"],
                "geometry": [
                    Point(-95, 37),
                    LineString([(-95, 37), (-90, 35), (-85, 38)]),
                    Polygon([(-95, 37), (-90, 35), (-85, 38), (-95, 37)]),
                ],
            }
        )

        # Convert to pandas DataFrame
        df = pd.DataFrame(gdf)
        manager = self.factory.create()(df)

        # Convert to JSON
        json_str = manager.to_json_str()
        json_data = json.loads(json_str)

        # Check that all geometry types are serialized as strings
        assert len(json_data) == 3

        # Point geometry
        assert isinstance(json_data[0]["geometry"], str)
        assert "POINT" in json_data[0]["geometry"]

        # LineString geometry
        assert isinstance(json_data[1]["geometry"], str)
        assert "LINESTRING" in json_data[1]["geometry"]

        # Polygon geometry
        assert isinstance(json_data[2]["geometry"], str)
        assert "POLYGON" in json_data[2]["geometry"]

    def test_search_with_index_column_name_conflict(self) -> None:
        df = pd.DataFrame(
            {"x": [10, 20, 30], "y": ["foo", "bar", "baz"]},
        )
        df.index = pd.Index([1, 2, 3], name="x")
        manager = self.factory.create()(df)
        # Should not raise ValueError: cannot insert x, already exists
        result = manager.search("foo")
        assert result.get_num_rows() == 1
        # Index should be preserved
        assert result._original_data.index.name == "x"

    def test_search_with_multiindex_column_name_conflict(self) -> None:
        df = pd.DataFrame(
            {"x": [10, 20, 30], "y": ["foo", "bar", "baz"]},
            index=pd.MultiIndex.from_tuples(
                [(1, "a"), (2, "b"), (3, "c")], names=["x", "level"]
            ),
        )
        manager = self.factory.create()(df)
        # Should not raise ValueError: cannot insert x, already exists
        result = manager.search("bar")
        assert result.get_num_rows() == 1
        # MultiIndex should be preserved with original names
        assert list(result._original_data.index.names) == ["x", "level"]

    @pytest.mark.requires("pint_pandas")
    def test_to_json_str_pint_pandas_series(self) -> None:
        """pint-pandas quantities display as readable strings in tables."""
        import pandas as pd
        import pint_pandas  # noqa: F401 — registers pint dtypes with pandas

        series = pd.Series([1, 2, 3, 4], dtype="pint[meter]")
        manager = self.factory.create()(series.to_frame(name="value"))
        json_str = manager.to_json_str()
        json_data = json.loads(json_str)

        expected = [{"value": value} for value in series.astype(str)]
        assert json_data == expected

    @pytest.mark.requires("pint")
    def test_to_json_str_object_column_of_pint_quantities(self) -> None:
        """Object columns of bare pint.Quantity stringify instead of nested dicts."""
        import pandas as pd
        import pint

        series = pd.Series(
            [
                pint.Quantity("1 sec"),
                pint.Quantity("3 min"),
                pint.Quantity("0.3 hours"),
            ]
        )
        manager = self.factory.create()(series.to_frame(name="mixed"))
        json_data = json.loads(manager.to_json_str())

        assert json_data == [{"mixed": str(value)} for value in series]

    def test_extension_column_needs_stringify_skips_json_primitives(
        self,
    ) -> None:
        """Extension columns with JSON-safe scalars should not be stringified."""
        import pandas as pd

        series = pd.Series([1.1, 2.2, 3.3])
        with patch(
            "pandas.api.types.is_extension_array_dtype", return_value=True
        ):
            assert not _extension_column_needs_stringify(series)

    def test_stringify_preserving_nulls(self) -> None:
        series = pd.Series(["value", None], dtype="string")

        result = _stringify_preserving_nulls(series)

        assert result.dtype == object
        assert result.tolist() == ["value", None]

    def test_stringify_preserving_nulls_skips_mask_for_complete_series(
        self,
    ) -> None:
        series = Mock()
        notna_mask = Mock()
        stringified = Mock()
        series.apply.return_value = stringified
        notna_mask.all.return_value = True

        result = _stringify_preserving_nulls(series, notna_mask)

        assert result is stringified
        series.notna.assert_not_called()
        stringified.astype.assert_not_called()
        stringified.where.assert_not_called()

    def test_extension_column_needs_stringify_for_rich_extension_values(
        self,
    ) -> None:
        """Extension columns with nested JSON values should be stringified."""
        import pandas as pd

        series = pd.Series([SimpleNamespace(x=1.1)])
        with patch(
            "pandas.api.types.is_extension_array_dtype", return_value=True
        ):
            assert _extension_column_needs_stringify(series)

    def test_extension_column_needs_stringify_with_duplicate_index(
        self,
    ) -> None:
        """Duplicate labels should not break extension-array sampling."""
        import pandas as pd

        series = pd.Series([1.1, 2.2], index=[0, 0])
        with patch(
            "pandas.api.types.is_extension_array_dtype", return_value=True
        ):
            assert not _extension_column_needs_stringify(series)

    def test_to_json_str_keeps_numeric_extension_columns(self) -> None:
        """Numeric extension-array columns stay numeric in table JSON."""
        import pandas as pd

        df = pd.DataFrame({"value": [1.1, 2.2, 3.3]})
        manager = self.factory.create()(df)
        with patch(
            "pandas.api.types.is_extension_array_dtype", return_value=True
        ):
            json_data = json.loads(manager.to_json_str())

        assert json_data == [{"value": 1.1}, {"value": 2.2}, {"value": 3.3}]

    def test_to_json_str_extension_column_preserves_null(self) -> None:
        series = pd.Series([(1.0,), None], dtype="category")
        manager = self.factory.create()(series.to_frame(name="value"))

        json_data = json.loads(manager.to_json_str())

        assert json_data == [{"value": "(1.0,)"}, {"value": None}]

    def test_to_json_str_preserves_all_null_extension_nan_for_frontend(
        self,
    ) -> None:
        series = pd.Series([None], dtype="category")
        manager = self.factory.create()(series.to_frame(name="value"))

        assert manager.to_json_str(strict_json=False) == '[{"value":NaN}]'

    def test_to_json_str_preserves_mixed_extension_nan_for_frontend(
        self,
    ) -> None:
        series = pd.Series([7, None], dtype="category")
        manager = self.factory.create()(series.to_frame(name="value"))

        assert manager.to_json_str(strict_json=False) == (
            '[{"value":7},{"value":NaN}]'
        )

    def test_to_json_str_converts_extension_nan_for_export(self) -> None:
        series = pd.Series(["kept", None], dtype="category")
        manager = self.factory.create()(series.to_frame(name="value"))

        payload = manager.to_json_str(strict_json=True)

        assert payload == '[{"value":"kept"},{"value":null}]'
        assert msgspec.json.decode(payload) == [
            {"value": "kept"},
            {"value": None},
        ]

    def test_to_json_str_converts_all_null_extension_nan_for_export(
        self,
    ) -> None:
        series = pd.Series([None], dtype="category")
        manager = self.factory.create()(series.to_frame(name="value"))

        payload = manager.to_json_str(strict_json=True)

        assert payload == '[{"value":null}]'
        assert msgspec.json.decode(payload) == [{"value": None}]

    def test_to_arrow_ipc_fallback_for_unsupported_extension_dtype(
        self,
    ) -> None:
        """to_arrow_ipc falls back when a column has an extension dtype
        that PyArrow cannot convert (e.g. pint-pandas)."""
        import pyarrow as pa

        from marimo._plugins.ui._impl.tables import pandas_table as pt

        df = pd.DataFrame({"a": [1, 2, 3], "b": [4.0, 5.0, 6.0]})
        manager = self.factory.create()(df)

        # Make the first IPC write raise, simulating an unsupported
        # extension dtype.
        original_write = pt._dataframe_to_arrow_ipc

        call_count = 0

        def patched_write(frame: pd.DataFrame) -> bytes:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise pa.lib.ArrowTypeError("unsupported extension type")
            return original_write(frame)

        with patch.object(pt, "_dataframe_to_arrow_ipc", patched_write):
            result = manager.to_arrow_ipc()

        assert isinstance(result, bytes)
        assert len(result) > 0
        # Verify the result is valid Arrow IPC data by reading it back
        buf = pa.BufferReader(result)
        table = pa.ipc.open_file(buf).read_all()
        assert table.num_rows == 3
        assert set(table.column_names) == {"a", "b"}
