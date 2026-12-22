from __future__ import annotations

import base64
import csv
import datetime
import io
import json
import os
import sys
from decimal import Decimal
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from marimo._dependencies.dependencies import DependencyManager
from marimo._plugins.ui._impl.charts import altair_transformer
from marimo._plugins.ui._impl.charts.altair_transformer import (
    _data_to_csv_string,
    _data_to_json_string,
    _to_marimo_arrow,
    _to_marimo_csv,
    _to_marimo_inline_csv,
    _to_marimo_json,
    register_transformers,
    sanitize_nan_infs,
)
from tests._data.mocks import DFType, create_dataframes

HAS_DEPS = DependencyManager.pandas.has() and DependencyManager.altair.has()

if TYPE_CHECKING:
    import pyarrow as pa
    from narwhals.stable.v2.typing import IntoDataFrame

    from marimo._plugins.ui._impl.charts.altair_transformer import Data


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"A": [1, 2, 3], "B": ["a", "b", "c"]},
    ),
)
def test_to_marimo_json(df: IntoDataFrame):
    result = _to_marimo_json(df)

    assert isinstance(result, dict)
    assert "url" in result
    assert "format" in result
    assert result["format"] == {"type": "json"}


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"A": [1, 2, 3], "B": ["a", "b", "c"]},
    ),
)
def test_to_marimo_csv(df: IntoDataFrame):
    result = _to_marimo_csv(df)

    assert isinstance(result, dict)
    assert "url" in result
    assert "format" in result
    assert result["format"] == {"type": "csv"}


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"A": [1, 2, 3], "B": ["a", "b", "c"]},
    ),
)
def test_to_marimo_inline_csv(df: IntoDataFrame):
    result = _to_marimo_inline_csv(df)

    assert isinstance(result, dict)
    assert "url" in result
    assert result["url"].startswith("data:text/csv;base64,")
    assert "format" in result
    assert result["format"] == {"type": "csv"}


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"A": [1, 2, 3], "B": ["a", "b", "c"]},
    ),
)
def test_data_to_json_string(df: IntoDataFrame):
    result = _data_to_json_string(df)

    assert isinstance(result, str)
    parsed = json.loads(result)
    assert len(parsed) == 3
    assert all(set(item.keys()) == {"A", "B"} for item in parsed)


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    # We skip pyarrow because it's csv is formatted differently
    create_dataframes({"A": [1, 2, 3], "B": ["a", "b", "c"]}),
)
def test_data_to_csv_string(df: IntoDataFrame):
    result = _data_to_csv_string(df)

    assert isinstance(result, str)
    lines = result.strip().split("\n")
    assert len(lines) == 4  # header + 3 data rows
    assert lines[0].startswith('"A","B"') or lines[0].startswith("A,B")


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes({}, exclude=["ibis", "duckdb"]),
)
def test_to_marimo_json_empty_dataframe(df: IntoDataFrame):
    result = _to_marimo_json(df)

    assert isinstance(result, dict)
    assert "url" in result
    assert "format" in result
    assert result["format"] == {"type": "json"}
    assert result["url"].startswith("data:application/json;base64,")


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"A": [1, 1, 3], "B": ["a", None, "c"], "C": [True, False, None]},
        exclude=["duckdb"],
    ),
)
def test_to_marimo_csv_with_missing_values(df: IntoDataFrame):
    result = _to_marimo_csv(df)

    assert isinstance(result, dict)
    assert "url" in result
    assert "format" in result
    assert result["format"] == {"type": "csv"}
    assert result["url"].startswith("data:text/csv;base64,")


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"A": range(10000), "B": [f"value_{i}" for i in range(10000)]},
    ),
)
def test_to_marimo_inline_csv_large_dataset(df: IntoDataFrame):
    result = _to_marimo_inline_csv(df)

    assert isinstance(result, dict)
    assert "url" in result
    assert result["url"].startswith("data:text/csv;base64,")
    assert "format" in result
    assert result["format"] == {"type": "csv"}

    # Verify the content of the inline CSV
    base64_data = result["url"].split(",")[1]
    decoded_data = base64.b64decode(base64_data).decode("utf-8")
    assert decoded_data.startswith(('"A","B"', "A,B"))
    lines = decoded_data.strip().split("\n")
    assert len(lines) == 10001  # header + 10000 data rows


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    # We skip pyarrow because it's json is missing new lines
    create_dataframes({"A": [1, 2, 3], "B": ['a"b', "c,d", "e\nf"]}),
)
def test_data_to_json_string_with_special_characters(
    df: IntoDataFrame,
):
    result = _data_to_json_string(df)

    assert isinstance(result, str)
    parsed = json.loads(result)
    assert len(parsed) == 3
    assert parsed[0]["B"] == 'a"b'
    assert parsed[1]["B"] == "c,d"
    assert parsed[2]["B"] == "e\nf" or parsed[2]["B"] == "ef"


@pytest.mark.skipif(
    not HAS_DEPS or not DependencyManager.pyarrow.has(),
    reason="optional dependencies not installed",
)
@pytest.mark.parametrize("error", [ValueError, NotImplementedError])
def test_to_marimo_arrow_with_duration_export_failure(error: type[Exception]):
    import narwhals.stable.v2 as nw
    import pandas as pd

    df = pd.DataFrame({"a.b": [1.0, 2.0, 3.0], "n": [1, 2, 3]})
    df["d"] = pd.to_timedelta([1, 2, 3], unit="D")

    with (
        patch(
            "marimo._plugins.ui._impl.tables.pandas_table._dataframe_to_arrow_ipc",
            side_effect=error("Arrow export failed"),
        ),
        patch(
            "marimo._plugins.ui._impl.charts.altair_transformer.mo_data.csv"
        ) as export_csv,
    ):
        export_csv.return_value.url = "test.csv"
        result = _to_marimo_arrow(nw.from_native(df))

    assert result == {"url": "test.csv", "format": {"type": "csv"}}
    export_csv.assert_called_once_with(
        os.linesep.join(
            ("a.b,n,d", "1.0,1,1 days", "2.0,2,2 days", "3.0,3,3 days", "")
        ).encode()
    )


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "int": [1, 2, 3],
            "float": [1.1, 2.2, 3.3],
            "bool": [True, False, True],
            "datetime": [
                datetime.datetime(2023, 1, 1, 1),
                datetime.datetime(2023, 1, 2, 1),
                datetime.datetime(2023, 1, 3, 1),
            ],
            "category": ["a", "b", "c"],
        },
        exclude=["ibis"],
    ),
)
def test_data_to_csv_string_with_different_dtypes(df: IntoDataFrame):
    result = _data_to_csv_string(df)
    assert isinstance(result, str)


@patch("altair.data_transformers")
@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_register_transformers(mock_data_transformers: MagicMock):
    register_transformers()

    assert mock_data_transformers.register.call_count == 5
    mock_data_transformers.register.assert_any_call("marimo", _to_marimo_csv)
    mock_data_transformers.register.assert_any_call(
        "marimo_inline_csv", _to_marimo_inline_csv
    )
    mock_data_transformers.register.assert_any_call(
        "marimo_json", _to_marimo_json
    )
    mock_data_transformers.register.assert_any_call(
        "marimo_csv", _to_marimo_csv
    )
    mock_data_transformers.register.assert_any_call(
        "marimo_arrow", _to_marimo_arrow
    )


SUPPORTS_ARROW_IPC: list[DFType] = [
    "pandas",
    "polars",
    "lazy-polars",
    "pyarrow",
]


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"A": [1, 2, 3], "B": ["a", "b", "c"]}, include=SUPPORTS_ARROW_IPC
    ),
)
def test_to_marimo_arrow(df: IntoDataFrame):
    result = _to_marimo_arrow(df)

    assert isinstance(result, dict)
    assert "url" in result
    assert "format" in result
    print(type(df))
    assert result["format"] == {"type": "arrow"}


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"A": [1, 2, 3], "B": ["a", "b", "c"]},
        include=SUPPORTS_ARROW_IPC,
        exclude=["pyarrow"],
    ),
)
def test_to_marimo_arrow_without_pyarrow(df: IntoDataFrame):
    import pandas as pd

    with (
        patch.object(DependencyManager.pyarrow, "has", return_value=False),
        patch.dict(sys.modules, {"pyarrow": None}),
        patch(
            "marimo._plugins.ui._impl.charts.altair_transformer.LOGGER.warning",
            side_effect=OSError("[WinError 1] Incorrect function"),
        ) as warning,
    ):
        result = _to_marimo_arrow(df)

    if isinstance(df, pd.DataFrame):
        assert result == _to_marimo_csv(df)
    else:
        # Polars can serialize Arrow IPC without pyarrow.
        assert result["format"] == {"type": "arrow"}
    warning.assert_not_called()


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {"A": [1, 2, 3], "B": ["a", "b", "c"]}, exclude=SUPPORTS_ARROW_IPC
    ),
)
def test_to_marimo_arrow_fallback(df: IntoDataFrame):
    result = _to_marimo_arrow(df)

    # Should fallback to CSV format
    assert isinstance(result, dict)
    assert "url" in result
    assert "format" in result
    assert result["format"] == {"type": "csv"}


@pytest.mark.skipif(
    not HAS_DEPS or not DependencyManager.pyarrow.has(),
    reason="optional dependencies not installed",
)
def test_to_marimo_arrow_with_duration():
    import narwhals.stable.v2 as nw
    import pandas as pd
    import pyarrow as pa

    df = pd.DataFrame({"a.b": [1.0, 2.0, 3.0], "n": [1, 2, 3]})
    df["d"] = pd.to_timedelta([1, 2, 3], unit="D")

    with patch(
        "marimo._plugins.ui._impl.charts.altair_transformer.mo_data.arrow"
    ) as export_arrow:
        result = _to_marimo_arrow(nw.from_native(df))

    assert result["format"] == {"type": "arrow"}
    export_arrow.assert_called_once()
    exported = pa.ipc.open_file(export_arrow.call_args.args[0]).read_all()
    pd.testing.assert_frame_equal(exported.to_pandas(), df)


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_to_marimo_arrow_with_duration_without_pyarrow():
    import narwhals.stable.v2 as nw
    import pandas as pd

    df = pd.DataFrame({"a.b": [1.0, 2.0, 3.0], "n": [1, 2, 3]})
    df["d"] = pd.to_timedelta([1, 2, 3], unit="D")
    wrapped = nw.from_native(df)

    with (
        patch.dict(sys.modules, {"pyarrow": None}),
        patch(
            "marimo._plugins.ui._impl.charts.altair_transformer.mo_data.csv"
        ) as export_csv,
    ):
        export_csv.return_value.url = "test.csv"
        result = _to_marimo_arrow(wrapped)

    assert result == {"url": "test.csv", "format": {"type": "csv"}}
    export_csv.assert_called_once_with(
        os.linesep.join(
            ("a.b,n,d", "1.0,1,1 days", "2.0,2,2 days", "3.0,3,3 days", "")
        ).encode()
    )


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_to_marimo_arrow_csv_fallback_reuses_prepared_data() -> None:
    import narwhals.stable.v2 as nw
    import pandas as pd

    df = nw.from_native(
        pd.DataFrame(
            {
                "a.b": [1.0, float("inf"), float("-inf"), None],
                "n": [1, 2, 3, 4],
            }
        )
    )
    with (
        patch.object(
            altair_transformer,
            "_prepare_chart_data",
            wraps=altair_transformer._prepare_chart_data,
        ) as prepare_chart_data,
        patch.dict(sys.modules, {"pyarrow": None}),
        patch(
            "marimo._plugins.ui._impl.charts.altair_transformer.mo_data.csv"
        ) as export_csv,
    ):
        export_csv.return_value.url = "test.csv"
        result = _to_marimo_arrow(df)

    prepare_chart_data.assert_called_once_with(df)
    assert result == {"url": "test.csv", "format": {"type": "csv"}}
    export_csv.assert_called_once_with(
        os.linesep.join(
            ("a.b,n", "1.0,1", "Infinity,2", "-Infinity,3", ",4", "")
        ).encode()
    )


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "a.b": [1.25, float("inf"), float("nan")],
            "label": ["001", "inf", "NaN"],
        }
    ),
)
def test_csv_normalizes_nonfinite_floats_without_changing_text(
    df: IntoDataFrame,
):
    result = _to_marimo_inline_csv(df)
    encoded = result["url"].split(",", 1)[1]
    assert list(
        csv.reader(io.StringIO(base64.b64decode(encoded).decode()))
    ) == [
        ["a.b", "label"],
        ["1.25", "001"],
        ["Infinity", "inf"],
        ["", "NaN"],
    ]


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_csv_preserves_narrow_floats_as_vega_numbers():
    import pandas as pd

    df = pd.DataFrame(
        {
            "half": pd.Series([65504, 0.1], dtype="float16"),
            "single": pd.Series([100000008, 0.1], dtype="float32"),
            "nullable": pd.Series([100000008, None], dtype="Float32"),
        }
    )
    rows = csv.DictReader(io.StringIO(_data_to_csv_string(df)))
    assert [
        {key: float(value) if value else None for key, value in row.items()}
        for row in rows
    ] == [
        {"half": 65504, "single": 100000008, "nullable": 100000008},
        {
            "half": float(df["half"][1]),
            "single": float(df["single"][1]),
            "nullable": None,
        },
    ]


def _export_arrow_table(data: Data) -> pa.Table:
    import pyarrow as pa

    with patch(
        "marimo._plugins.ui._impl.charts.altair_transformer.mo_data.arrow"
    ) as export_arrow:
        export_arrow.return_value.url = "test.arrow"
        result = _to_marimo_arrow(data)

    assert result == {"url": "test.arrow", "format": {"type": "arrow"}}
    export_arrow.assert_called_once()
    return pa.ipc.open_file(export_arrow.call_args.args[0]).read_all()


@pytest.mark.requires("pyarrow")
def test_arrow_export_unifies_chunk_dictionaries() -> None:
    import pyarrow as pa

    colors = pa.chunked_array(
        [
            pa.array(["red", None]).dictionary_encode(),
            pa.array(["blue", "red"]).dictionary_encode(),
        ]
    )
    data = pa.table({"color": colors})

    restored = _export_arrow_table(data)

    assert restored.schema == data.schema
    assert restored["color"].to_pylist() == ["red", None, "blue", "red"]


@pytest.mark.skipif(
    not HAS_DEPS or not DependencyManager.pyarrow.has(),
    reason="optional dependencies not installed",
)
@pytest.mark.parametrize("dtype", ["float32", "float64"])
@pytest.mark.parametrize("wrapped", [False, True])
def test_nullable_floats_export_unmasked_nan_as_null(
    dtype: str, wrapped: bool
):
    import narwhals.stable.v2 as nw
    import numpy as np
    import pandas as pd
    import pyarrow as pa

    # Arithmetic can produce NaN without setting the nullable array's mask.
    values = pd.arrays.FloatingArray(
        np.array([np.inf, -np.inf, np.nan, 1.0], dtype=dtype),
        np.array([False, False, False, True]),
    )
    df = pd.DataFrame({"value": values})
    data = nw.from_native(df) if wrapped else df
    table = _export_arrow_table(data)
    assert table.column("value").type == pa.from_numpy_dtype(dtype)
    assert table.to_pydict() == {"value": [np.inf, -np.inf, None, None]}
    assert list(csv.reader(io.StringIO(_data_to_csv_string(data)))) == [
        ["value"],
        ["Infinity"],
        ["-Infinity"],
        [""],
        [""],
    ]


@pytest.mark.skipif(
    not HAS_DEPS or not DependencyManager.pyarrow.has(),
    reason="optional dependencies not installed",
)
def test_wrapped_pandas_preserves_local_dates_and_missing_timestamps():
    import narwhals.stable.v2 as nw
    import pandas as pd
    import pyarrow as pa

    df = pd.DataFrame(
        {
            "day": pd.array(
                [datetime.date(2026, 1, 1), None],
                dtype=pd.ArrowDtype(pa.date32()),
            ),
            "time": pd.to_datetime(
                ["2026-01-02 03:04:05.123456", None], utc=True
            ),
            "value": pd.array([float("inf"), None], dtype="Float32"),
        }
    )
    wrapped = nw.from_native(df)
    day = "2026-01-01T00:00:00"
    timestamp = "2026-01-02T03:04:05.123456+0000"
    assert _export_arrow_table(wrapped).to_pydict() == {
        "day": [day, None],
        "time": [timestamp, None],
        "value": [float("inf"), None],
    }
    assert list(csv.reader(io.StringIO(_data_to_csv_string(wrapped)))) == [
        ["day", "time", "value"],
        [day, timestamp, "Infinity"],
        ["", "", ""],
    ]


@pytest.mark.skipif(
    not HAS_DEPS or not DependencyManager.pyarrow.has(),
    reason="optional dependencies not installed",
)
def test_wrapped_pandas_preserves_multiindex():
    import narwhals.stable.v2 as nw
    import pandas as pd

    df = pd.DataFrame(
        {"value": [1.0, float("-inf")]},
        index=pd.MultiIndex.from_tuples(
            [("a", 1), ("a", 2)], names=["group", "row"]
        ),
    )
    wrapped = nw.from_native(df)
    pd.testing.assert_frame_equal(_export_arrow_table(wrapped).to_pandas(), df)
    assert list(csv.reader(io.StringIO(_data_to_csv_string(wrapped)))) == [
        ["group", "row", "value"],
        ["a", "1", "1.0"],
        ["a", "2", "-Infinity"],
    ]


@pytest.mark.skipif(
    not DependencyManager.polars.has(), reason="requires polars"
)
@pytest.mark.parametrize("lazy", [False, True])
@pytest.mark.parametrize("name", ["*", "^a$"])
def test_polars_export_uses_literal_column_names(name: str, lazy: bool):
    import polars as pl

    date = "^a$" if name == "*" else "*"
    df = pl.DataFrame(
        {
            name: [0.5, float("inf")],
            "a": ["inf", "a"],
            date: [datetime.date(2026, 1, 2), None],
        }
    )
    data = df.lazy() if lazy else df
    assert list(csv.reader(io.StringIO(_data_to_csv_string(data)))) == [
        [name, "a", date],
        ["0.5", "inf", "2026-01-02T00:00:00"],
        ["Infinity", "a", ""],
    ]


@pytest.mark.skipif(
    not DependencyManager.polars.has() or not DependencyManager.pyarrow.has(),
    reason="requires polars and pyarrow",
)
@pytest.mark.parametrize("lazy", [False, True])
@pytest.mark.parametrize("name", ["*", "^a$"])
def test_polars_arrow_preserves_literal_columns(name: str, lazy: bool):
    import polars as pl
    import pyarrow as pa

    df = pl.DataFrame(
        {
            name: [0.25, float("inf"), float("nan")],
            "a": [10, 20, 30],
            "__marimo_0": ["inf", "-inf", "NaN"],
        }
    )
    data = df.lazy() if lazy else df
    table = _export_arrow_table(data)
    assert table.column_names == [name, "a", "__marimo_0"]
    assert table.schema.field("a").type == pa.int64()
    assert table.to_pydict() == {
        name: [0.25, float("inf"), None],
        "a": [10, 20, 30],
        "__marimo_0": ["inf", "-inf", "NaN"],
    }
    with (
        patch.object(
            pl.DataFrame, "write_ipc", side_effect=NotImplementedError
        ),
        patch(
            "marimo._plugins.ui._impl.charts.altair_transformer.mo_data.csv"
        ) as export_csv,
    ):
        _to_marimo_arrow(data)
    export_csv.assert_called_once_with(
        f"{name},a,__marimo_0\n0.25,10,inf\nInfinity,20,-inf\n,30,NaN\n".encode()
    )


def test_dict_csv_fallback_preserves_infinities_and_text():
    data = {
        "value": [float("inf"), float("-inf"), float("nan")],
        "label": ["inf", "-inf", "NaN"],
    }
    with patch(
        "marimo._plugins.ui._impl.charts.altair_transformer.mo_data.csv"
    ) as export_csv:
        _to_marimo_arrow(data)
    expected = "value,label\nInfinity,inf\n-Infinity,-inf\n,NaN\n"
    export_csv.assert_called_once_with(expected.encode())
    assert _data_to_csv_string(data) == expected


@pytest.mark.skipif(
    not HAS_DEPS or not DependencyManager.pyarrow.has(),
    reason="optional dependencies not installed",
)
def test_pandas_arrow_preserves_native_integers():
    import pandas as pd

    limit = 2**53 - 1
    df = pd.DataFrame(
        {
            "safe": pd.array([-limit, limit, None], dtype="Int64"),
            "unsigned": pd.array([2**63 + 1, 2**63 + 2, None], dtype="UInt64"),
            "signed": pd.array([-(2**53 + 1), 1, None], dtype="Int64"),
        }
    )
    assert _export_arrow_table(df).to_pydict() == {
        "safe": [-limit, limit, None],
        "unsigned": [2**63 + 1, 2**63 + 2, None],
        "signed": [-(2**53 + 1), 1, None],
    }


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_csv_preserves_index_and_object_columns_beside_infinity():
    import numpy as np
    import pandas as pd

    df = pd.DataFrame(
        {
            "value": [float("inf"), 1.25],
            "amount": [Decimal("2.50"), Decimal("3.75")],
            "coords": [np.array([1, 2]), None],
        },
        index=pd.Index([1, 2], name="offset"),
    )

    assert list(csv.reader(io.StringIO(_data_to_csv_string(df)))) == [
        ["offset", "value", "amount", "coords"],
        ["1", "Infinity", "2.50", "[1, 2]"],
        ["2", "1.25", "3.75", ""],
    ]


@pytest.mark.skipif(
    not HAS_DEPS or not DependencyManager.pyarrow.has(),
    reason="optional dependencies not installed",
)
def test_pandas_chart_exports_keep_field_order_and_local_times():
    import pandas as pd
    import pyarrow as pa

    # The same local hour occurs twice when daylight saving time ends.
    times = pd.to_datetime(
        ["2026-11-01 05:30:00.123456", "2026-11-01 06:30:00.123456", None],
        utc=True,
    ).tz_convert("America/New_York")
    df = pd.DataFrame(
        {
            0: [float("inf"), 1.25, None],
            1: times,
            2: pd.Categorical(["a", None, "b"]),
            3: pd.array([1, None, 3], dtype="Int16"),
        }
    )
    df.columns = pd.RangeIndex(4)
    original = df.copy()
    first = "2026-11-01T01:30:00.123456-04:00"
    second = "2026-11-01T01:30:00.123456-05:00"

    table = _export_arrow_table(df)
    assert table.column_names == ["0", "1", "2", "3"]
    assert not pa.types.is_dictionary(table.column("2").type)
    assert table.column("3").type == pa.int16()
    assert table.to_pydict() == {
        "0": [float("inf"), 1.25, None],
        "1": [first, second, ""],
        "2": ["a", None, "b"],
        "3": [1, None, 3],
    }
    assert list(csv.reader(io.StringIO(_data_to_csv_string(df)))) == [
        ["0", "1", "2", "3"],
        ["Infinity", first, "a", "1"],
        ["1.25", second, "", ""],
        ["", "", "b", "3"],
    ]
    pd.testing.assert_frame_equal(df, original)


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
def test_pandas_chart_exports_validate_fields():
    import pandas as pd

    with pytest.raises(ValueError, match="Column names must be strings"):
        _data_to_csv_string(pd.DataFrame({42: [1.0]}))
    with pytest.raises(ValueError, match="Hierarchical indices"):
        _data_to_csv_string(
            pd.DataFrame({"x": [1]}, index=pd.MultiIndex.from_tuples([(1, 2)]))
        )
    with pytest.raises(ValueError, match="not supported by Altair"):
        _data_to_csv_string(
            pd.DataFrame({"d": pd.to_timedelta([1], unit="D")})
        )


@pytest.mark.skipif(
    not HAS_DEPS or not DependencyManager.pyarrow.has(),
    reason="optional dependencies not installed",
)
@pytest.mark.parametrize("dtype", ["sparse", "arrow", "nullable"])
def test_to_marimo_arrow_accepts_pandas_extension_floats(dtype):
    import pandas as pd
    import pyarrow as pa

    values = [1.0, float("inf"), None]
    if dtype == "sparse":
        series = pd.Series(values, dtype=pd.SparseDtype("float64"))
    elif dtype == "arrow":
        series = pd.Series(values, dtype=pd.ArrowDtype(pa.float16()))
    else:
        series = pd.Series(values, dtype="Float64")

    df = pd.DataFrame({"value": series})
    assert _export_arrow_table(df).to_pydict() == {"value": values}
    rows = list(csv.reader(io.StringIO(_data_to_csv_string(df))))
    assert rows == [
        ["value"],
        ["1.0"],
        ["Infinity"],
        [""],
    ]


@pytest.mark.skipif(
    not HAS_DEPS or not DependencyManager.pyarrow.has(),
    reason="optional dependencies not installed",
)
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "a.b": [1.0, float("inf"), float("-inf"), float("nan"), None],
            "date": [datetime.date(2026, 12, 15)] * 5,
        },
        include=SUPPORTS_ARROW_IPC,
    ),
)
def test_to_marimo_arrow_preserves_infinities_and_formats_dates(
    df: IntoDataFrame,
):
    assert _export_arrow_table(df).to_pydict() == {
        "a.b": [1.0, float("inf"), float("-inf"), None, None],
        "date": ["2026-12-15T00:00:00"] * 5,
    }


@pytest.mark.skipif(not HAS_DEPS, reason="optional dependencies not installed")
@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "int": [1, 2, 3],
            "float": [1.1, 2.2, 3.3],
            "bool": [True, False, True],
            "datetime": [
                datetime.datetime(2023, 1, 1, 1),
                datetime.datetime(2023, 1, 2, 1),
                datetime.datetime(2023, 1, 3, 1),
            ],
            "category": ["a", "b", "c"],
        },
        include=SUPPORTS_ARROW_IPC,
    ),
)
def test_to_marimo_arrow_different_dtypes(df: IntoDataFrame):
    result = _to_marimo_arrow(df)

    assert isinstance(result, dict)
    assert "url" in result
    assert "format" in result
    assert result["format"] == {"type": "arrow"}


@pytest.mark.parametrize(
    "df",
    create_dataframes(
        {
            "A": [1.0, float("nan"), 3.0],
            "B": [float("inf"), 2.0, float("-inf")],
        },
    ),
)
def test_sanitize_nan_infs_preserves_df_type(df: IntoDataFrame):
    """Test that sanitize_nan_infs preserves eager dataframe type."""
    original_type = type(df)

    result = sanitize_nan_infs(df)

    assert type(result) is original_type
