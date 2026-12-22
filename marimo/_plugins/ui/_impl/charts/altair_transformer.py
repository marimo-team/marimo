# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import base64
import math
from typing import TYPE_CHECKING, Any, Literal, TypedDict, TypeGuard

import narwhals.stable.v2 as nw
from narwhals.stable.v2.dependencies import (
    is_polars_dataframe,
    is_polars_lazyframe,
    is_pyarrow_table,
)
from narwhals.stable.v2.typing import IntoFrame

import marimo._output.data.data as mo_data
from marimo import _loggers
from marimo._dependencies.dependencies import DependencyManager
from marimo._plugins.ui._impl.tables.default_table import is_column_oriented
from marimo._plugins.ui._impl.tables.utils import (
    get_table_manager,
    get_table_manager_or_none,
)
from marimo._utils.data_uri import build_data_url
from marimo._utils.narwhals_utils import (
    make_lazy,
    try_from_native,
)

if TYPE_CHECKING:
    import pandas as pd

    from marimo._utils.narwhals_utils import FrameSchema, WrappedFrame

LOGGER = _loggers.marimo_logger()

Data = dict[Any, Any] | IntoFrame | nw.DataFrame[Any] | nw.LazyFrame[Any]
_CSV_INFINITY = {math.inf: "Infinity", -math.inf: "-Infinity"}


class _JsonFormatDict(TypedDict):
    type: Literal["json"]


class _CsvFormatDict(TypedDict):
    type: Literal["csv"]


class _ArrowFormatDict(TypedDict):
    type: Literal["arrow"]


class _TransformResult(TypedDict):
    url: str
    format: _CsvFormatDict | _JsonFormatDict | _ArrowFormatDict


def _to_marimo_json(data: Data, **kwargs: Any) -> _TransformResult:
    """
    Custom implementation of altair.utils.data.to_json that
    returns a VirtualFile URL instead of writing to disk.
    """
    del kwargs
    data_json = _data_to_json_string(data)
    virtual_file = mo_data.json(data_json.encode("utf-8"))
    return {"url": virtual_file.url, "format": {"type": "json"}}


def _to_marimo_csv(data: Data, **kwargs: Any) -> _TransformResult:
    """
    Custom implementation of altair.utils.data.to_csv that
    returns a VirtualFile URL instead of writing to disk.
    """
    del kwargs
    return _export_csv(_data_to_csv_string(data))


def _to_marimo_arrow(data: Data, **kwargs: Any) -> _TransformResult:
    """
    Convert data to arrow format, falls back to CSV if not possible.
    """
    del kwargs
    prepared = _prepare_chart_data(data)
    try:
        arrow_data = prepared
        if (
            is_polars_dataframe(prepared)
            or is_polars_lazyframe(prepared)
            or is_pyarrow_table(prepared)
        ):
            arrow_data = _normalize_frame_floats(prepared, target="arrow")
        data_arrow = get_table_manager(arrow_data).to_arrow_ipc()
    except NotImplementedError:
        pass
    except Exception as e:
        LOGGER.warning(
            f"Failed to convert data to arrow format, falling back to CSV: {e}"
        )
    else:
        virtual_file = mo_data.arrow(data_arrow)
        return {"url": virtual_file.url, "format": {"type": "arrow"}}

    return _export_csv(_write_csv(prepared))


def _to_marimo_inline_csv(data: Data, **kwargs: Any) -> _TransformResult:
    """
    Custom implementation of altair.utils.data.to_csv that
    inlines the CSV data in the URL.
    """
    del kwargs
    data_csv = _data_to_csv_string(data)
    url = build_data_url(
        mimetype="text/csv",
        data=base64.b64encode(data_csv.encode("utf-8")),
    )
    return {"url": url, "format": {"type": "csv"}}


# Copied from https://github.com/altair-viz/altair/blob/0ca83784e2455f2b84d0f6d789af2abbe8814348/altair/utils/data.py#L263C1-L288C10
def _data_to_json_string(data: Data) -> str:
    """Return a JSON string representation of the input data"""
    data = _sanitize_for_json(data)

    tm = get_table_manager_or_none(data)
    if tm:
        return tm.to_json(ensure_ascii=True).decode("utf-8")

    raise NotImplementedError(
        "to_marimo_json only works with data expressed as a DataFrame "
        + f" or as a dict. Got {type(data)}"
    )


def _data_to_csv_string(data: Data) -> str:
    """Return a CSV string representation of the input data"""
    return _write_csv(_prepare_chart_data(data))


def _write_csv(prepared: Data) -> str:
    return get_table_manager(_normalize_csv_floats(prepared)).to_csv_str()


def _export_csv(csv: str) -> _TransformResult:
    virtual_file = mo_data.csv(csv.encode("utf-8"))
    return {"url": virtual_file.url, "format": {"type": "csv"}}


def _csv_cell(value: object) -> object:
    if isinstance(value, float):
        return None if math.isnan(value) else _CSV_INFINITY.get(value, value)
    return value


def _normalize_csv_floats(data: Data) -> Data:
    # Vega infers Infinity as numeric, but treats inf and NaN as text.
    if isinstance(data, dict):
        if is_column_oriented(data):
            return {
                key: [_csv_cell(value) for value in column]
                for key, column in data.items()
            }
        return {key: _csv_cell(value) for key, value in data.items()}

    if _is_pandas_dataframe(data):
        import numpy as np
        import pandas as pd

        result = data.copy(deep=False)
        for name, column in data.items():
            if not pd.api.types.is_float_dtype(column.dtype):
                continue
            # Vega parses CSV numbers as doubles, so print enough digits
            # to recover the exact value even for float16 and float32.
            if getattr(column.dtype, "itemsize", 0) < 8:
                column = column.astype("float64")
                result[name] = column
            if np.isinf(column).any():
                result[name] = column.astype(object).replace(_CSV_INFINITY)
        return result

    return _normalize_frame_floats(data, target="csv")


def _normalize_frame_floats(
    data: Data, *, target: Literal["arrow", "csv"]
) -> Data:
    frame = try_from_native(data)
    if frame is None:
        return data
    schema = frame.collect_schema()
    columns = []
    for index, dtype in enumerate(schema.values()):
        if not dtype.is_float():
            continue
        expr = nw.nth(index)
        if target == "arrow":
            # Vega treats NaN and null differently in filters.
            columns.append(expr.fill_nan(None))
            continue
        if dtype != nw.Float64:
            expr = expr.cast(nw.Float64)
        infinite_text = (
            nw.when(expr == math.inf)
            .then(nw.lit("Infinity"))
            .otherwise(
                nw.when(expr == -math.inf)
                .then(nw.lit("-Infinity"))
                .otherwise(None)
            )
        )
        columns.append(
            nw.when(expr.is_finite())
            .then(expr.cast(nw.String))
            .otherwise(infinite_text)
        )
    if not columns:
        return data
    if (
        isinstance(frame, nw.LazyFrame)
        and not frame.implementation.is_polars()
    ):
        # CSV requires materialization. Use eager expressions for SQL columns.
        frame = frame.collect()
    return _with_chart_columns(frame, schema, columns).to_native()


def _with_chart_columns(
    frame: WrappedFrame,
    schema: FrameSchema,
    columns: list[nw.Expr],
) -> WrappedFrame:
    # Older Polars can expand even positional references as selectors.
    renames = {}
    if frame.implementation.is_polars():
        for index, name in enumerate(schema):
            if name == "*" or (name.startswith("^") and name.endswith("$")):
                temporary = f"__marimo_{index}"
                while temporary in schema:
                    temporary += "_"
                renames[name] = temporary
    if not renames:
        return frame.with_columns(columns)
    return (
        frame.rename(renames)
        .with_columns(columns)
        .rename({temp: name for name, temp in renames.items()})
    )


def _is_pandas_dataframe(data: Data) -> TypeGuard[pd.DataFrame]:
    if not DependencyManager.pandas.imported():
        return False
    import pandas as pd

    return isinstance(data, pd.DataFrame)


def _prepare_chart_data(data: Data) -> Data:
    """Prepare Arrow and CSV for Vega without JSON's numeric conversions."""
    if _is_pandas_dataframe(data):
        return _prepare_pandas_chart_data(data)
    frame = try_from_native(data)
    if frame is None:
        return data

    try:
        frame = _format_temporal_columns(frame)
    except Exception as e:
        LOGGER.warning(f"Failed to format temporal columns: {e}")
    native = frame.to_native()
    if _is_pandas_dataframe(native):
        return _normalize_pandas_floats(native)
    return native


def _normalize_pandas_floats(data: pd.DataFrame) -> pd.DataFrame:
    import numpy as np
    import pandas as pd

    result = data.copy(deep=False)
    for name, column in data.items():
        dtype = column.dtype
        if isinstance(
            dtype, pd.api.extensions.ExtensionDtype
        ) and pd.api.types.is_float_dtype(dtype):
            # Nullable floats can contain NaNs outside the null mask.
            # Arrow's pandas conversion recognizes both on a NumPy array.
            result[name] = column.to_numpy(
                dtype=getattr(dtype, "numpy_dtype", None), na_value=np.nan
            )
    return result


def _prepare_pandas_chart_data(data: pd.DataFrame) -> pd.DataFrame:
    import numpy as np
    import pandas as pd

    if isinstance(data.index, pd.MultiIndex) or isinstance(
        data.columns, pd.MultiIndex
    ):
        raise ValueError("Hierarchical indices not supported")

    result = _normalize_pandas_floats(data)
    if isinstance(result.columns, pd.RangeIndex):
        result.columns = result.columns.astype(str)

    for name, column in result.items():
        if not isinstance(name, str):
            raise ValueError(
                f"Dataframe contains invalid column name: {name!r}. "
                "Column names must be strings"
            )
        dtype = column.dtype
        if isinstance(dtype, pd.CategoricalDtype):
            result[name] = column.astype(object)
        elif pd.api.types.is_object_dtype(dtype):
            result[name] = column.map(
                lambda value: (
                    value.tolist() if isinstance(value, np.ndarray) else value
                )
            )
        elif str(dtype).startswith(("datetime", "timestamp")):
            # Midnight needs a time component for Vega to use local time.
            result[name] = column.map(
                lambda value: "" if pd.isna(value) else value.isoformat()
            )
        elif str(dtype).startswith("timedelta"):
            raise ValueError(
                f'Field "{name}" has type "{dtype}" which is not supported by Altair. '
                "Please convert to either a timestamp or a numerical value."
            )
    return result


def _format_temporal_columns(
    data: WrappedFrame,
) -> WrappedFrame:
    schema = data.collect_schema()
    # Keep native dtypes when Altair would reject the frame's durations.
    if nw.Duration in schema.values():
        return data

    # Vega interprets date-only strings as UTC. Include a time for local dates.
    iso_format = "%Y-%m-%dT%H:%M:%S"
    columns = []
    for index, dtype in enumerate(schema.values()):
        if dtype == nw.Date:
            column = nw.nth(index)
            if data.implementation.is_polars():
                column = column.cast(nw.Datetime)
            columns.append(column.dt.to_string(iso_format))
        elif isinstance(dtype, nw.Datetime):
            offset = "%z" if dtype.time_zone is not None else ""
            columns.append(
                nw.nth(index).dt.to_string(f"{iso_format}%.f{offset}")
            )
    return _with_chart_columns(data, schema, columns) if columns else data


def _sanitize_for_json(data: Data) -> Data:
    import altair as alt

    if _is_pandas_dataframe(data) and "sanitize_pandas_dataframe" in dir(
        alt.utils
    ):
        sanitized: pd.DataFrame = alt.utils.sanitize_pandas_dataframe(data)  # type: ignore[attr-defined]
        return sanitized

    narwhals_data = try_from_native(data)
    if narwhals_data is not None and "sanitize_narwhals_dataframe" in dir(
        alt.utils
    ):
        try:
            return alt.utils.sanitize_narwhals_dataframe(
                narwhals_data  # type: ignore[arg-type]
            ).to_native()
        except Exception as e:
            LOGGER.warning(f"Failed to sanitize narwhals dataframe: {e}")
            return narwhals_data.to_native()

    return data


def sanitize_nan_infs(data: Any) -> Any:
    """Sanitize NaN and Inf values in Dataframes for JSON serialization."""
    frame = try_from_native(data)
    if frame is not None:
        df, undo = make_lazy(frame)

        # Get schema without collecting
        schema = df.collect_schema()

        for col, dtype in schema.items():
            # Only numeric columns can have NaN or Inf values
            if dtype.is_numeric():
                df = df.with_columns(
                    nw.when(nw.col(col).is_nan() | ~nw.col(col).is_finite())
                    .then(None)
                    .otherwise(nw.col(col))
                    .name.keep()
                )

        return undo(df)
    return data


def register_transformers() -> None:
    """
    Register custom data transformers for Altair.

    We register a CSV transformer and a JSON transformer. These
    transformers return a VirtualFile URL instead of writing to disk,
    which is the default behavior of Altair's to_csv and to_json.

    By registering these transformers, we are able to use
    much larger datasets.
    """
    import altair as alt

    # We keep the previous options, in case the user has set them
    # we don't want to override them.

    # Default to CSV. Due to the columnar nature of CSV, it is more efficient
    # than JSON for large datasets (~80% smaller file size).
    alt.data_transformers.register("marimo", _to_marimo_csv)  # type: ignore[arg-type]
    alt.data_transformers.register("marimo_inline_csv", _to_marimo_inline_csv)  # type: ignore[arg-type]
    alt.data_transformers.register("marimo_json", _to_marimo_json)  # type: ignore[arg-type]
    alt.data_transformers.register("marimo_csv", _to_marimo_csv)  # type: ignore[arg-type]
    alt.data_transformers.register("marimo_arrow", _to_marimo_arrow)  # type: ignore[arg-type]
