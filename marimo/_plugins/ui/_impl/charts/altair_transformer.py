# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import base64
import math
from typing import Any, Literal, TypedDict, Union

import narwhals.stable.v2 as nw
from narwhals.typing import IntoFrame

import marimo._output.data.data as mo_data
from marimo import _loggers
from marimo._dependencies.dependencies import DependencyManager
from marimo._plugins.ui._impl.tables.utils import (
    get_table_manager,
    get_table_manager_or_none,
)
from marimo._utils.data_uri import build_data_url
from marimo._utils.narwhals_utils import (
    can_narwhalify,
    make_lazy,
)

LOGGER = _loggers.marimo_logger()

# Use Union[] instead of X | Y for narwhals types — in older narwhals versions
# (e.g. 2.6.0 shipped in Pyodide), native frame types can be strings.
Data = Union[dict[Any, Any], IntoFrame, nw.DataFrame[Any], nw.LazyFrame[Any]]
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
    data = _maybe_sanitize_dataframe(data, for_json=False)
    manager = get_table_manager(data)
    try:
        data_arrow = manager.to_arrow_ipc()
    except NotImplementedError:
        pass
    except Exception as e:
        LOGGER.warning(
            f"Failed to convert data to arrow format, falling back to CSV: {e}"
        )
    else:
        virtual_file = mo_data.arrow(data_arrow)
        return {"url": virtual_file.url, "format": {"type": "arrow"}}

    # Retrying sanitization on a native frame can raise for unsupported dtypes.
    return _export_csv(
        get_table_manager(_normalize_csv_floats(data)).to_csv_str()
    )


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
    data = _maybe_sanitize_dataframe(data)

    tm = get_table_manager_or_none(data)
    if tm:
        return tm.to_json(ensure_ascii=True).decode("utf-8")

    raise NotImplementedError(
        "to_marimo_json only works with data expressed as a DataFrame "
        + f" or as a dict. Got {type(data)}"
    )


def _data_to_csv_string(data: Data) -> str:
    """Return a CSV string representation of the input data"""
    data = _maybe_sanitize_dataframe(data, for_json=False)
    return get_table_manager(_normalize_csv_floats(data)).to_csv_str()


def _export_csv(csv: str) -> _TransformResult:
    virtual_file = mo_data.csv(csv.encode("utf-8"))
    return {"url": virtual_file.url, "format": {"type": "csv"}}


def _normalize_csv_floats(data: Data) -> Data:
    # Vega infers Infinity as numeric, but treats inf and NaN as text.
    if DependencyManager.pandas.imported():
        import pandas as pd

        if isinstance(data, pd.DataFrame):
            result = data.copy(deep=False)
            for name, column in data.items():
                if pd.api.types.is_float_dtype(column.dtype):
                    values = column.astype(object)
                    nonfinite = values.isin(_CSV_INFINITY) | values.isna()
                    if nonfinite.any():
                        result[name] = values.where(
                            ~nonfinite, values.map(_CSV_INFINITY)
                        )
            return result

    if not can_narwhalify(data):
        return data

    frame = nw.from_native(data)
    columns = []
    for name, dtype in frame.collect_schema().items():
        if not dtype.is_float():
            continue
        expr = nw.col(name)
        if isinstance(dtype, getattr(nw, "Float16", ())):
            expr = expr.cast(nw.Float32)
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
    return frame.with_columns(columns).to_native()


def _format_temporal_columns(
    data: nw.DataFrame[Any] | nw.LazyFrame[Any],
) -> nw.DataFrame[Any] | nw.LazyFrame[Any]:
    schema = data.collect_schema()
    # Keep native dtypes when Altair would reject the frame's durations.
    if nw.Duration in schema.values():
        return data

    # Vega interprets date-only strings as UTC. Include a time for local dates.
    iso_format = "%Y-%m-%dT%H:%M:%S"
    columns = []
    for name, dtype in schema.items():
        if dtype == nw.Date:
            column = nw.col(name)
            if data.implementation.is_polars():
                column = column.cast(nw.Datetime)
            columns.append(column.dt.to_string(iso_format))
        elif isinstance(dtype, nw.Datetime):
            offset = "%z" if dtype.time_zone is not None else ""
            columns.append(
                nw.col(name).dt.to_string(f"{iso_format}%.f{offset}")
            )
    return data.with_columns(columns) if columns else data


def _maybe_sanitize_dataframe(data: Any, *, for_json: bool = True) -> Any:
    """Prepare a pandas or Narwhals DataFrame for serialization."""
    import altair as alt

    # First try to sanitize with sanitize_pandas_dataframe
    # because sanitize_narwhals_dataframe on pandas does not
    # produce a correct result.
    if DependencyManager.pandas.imported():
        import pandas as pd

        if isinstance(
            data, pd.DataFrame
        ) and "sanitize_pandas_dataframe" in dir(alt.utils):
            sanitized: pd.DataFrame = alt.utils.sanitize_pandas_dataframe(  # type: ignore[attr-defined]
                data
            )
            if not for_json:
                for name, column in data.items():
                    if pd.api.types.is_float_dtype(column.dtype):
                        sanitized[str(name)] = column
            return sanitized

    # Then try to sanitize with sanitize_narwhals_dataframe
    if can_narwhalify(data) and "sanitize_narwhals_dataframe" in dir(
        alt.utils
    ):
        narwhals_data = nw.from_native(data)
        try:
            # Arrow and CSV can represent infinities without the JSON sanitizer.
            if not for_json:
                return _format_temporal_columns(narwhals_data).to_native()

            import narwhals.stable.v1 as nw1

            res: nw1.DataFrame[Any] = alt.utils.sanitize_narwhals_dataframe(
                narwhals_data  # type: ignore[arg-type]
            )
            return res.to_native()  # type: ignore[return-value]
        except Exception as e:
            LOGGER.warning(f"Failed to sanitize narwhals dataframe: {e}")
            return narwhals_data.to_native()

    return data


def sanitize_nan_infs(data: Any) -> Any:
    """Sanitize NaN and Inf values in Dataframes for JSON serialization."""
    if can_narwhalify(data):
        df, undo = make_lazy(data)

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
