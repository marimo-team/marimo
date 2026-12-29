# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import functools
from collections import defaultdict
from collections.abc import Sequence
from itertools import islice, zip_longest
from typing import TYPE_CHECKING, Any, cast

from marimo._data.models import BinValue, ColumnStats, ExternalDataType
from marimo._dependencies.dependencies import DependencyManager
from marimo._messaging.msgspec_encoder import encode_json_str
from marimo._output.mime import MIME
from marimo._output.superjson import SuperJson
from marimo._plugins.core.web_component import JSONType
from marimo._plugins.ui._impl.tables.format import (
    FormatMapping,
    format_column,
    format_row,
)

if TYPE_CHECKING:
    from typing import TypeGuard

    from marimo._plugins.ui._contracts.table import SortArgs
from marimo._plugins.ui._impl.tables.pandas_table import (
    PandasTableManagerFactory,
)
from marimo._plugins.ui._impl.tables.polars_table import (
    PolarsTableManagerFactory,
)
from marimo._plugins.ui._impl.tables.table_manager import (
    ColumnName,
    FieldType,
    FieldTypes,
    TableCell,
    TableCoordinate,
    TableManager,
)

JsonTableData = (
    Sequence[str | int | float | bool | MIME | None]
    | Sequence[JSONType]
    | list[JSONType]
    | dict[str, Sequence[str | int | float | bool | MIME | None]]
    | dict[str, JSONType]
)

# For non-column-oriented data, we use "key" and "value" as the column names
KEY = "key"
VALUE = "value"
MAX_ROWS_TO_SCAN = 1000  # only scan first 1000 rows to infer column names


class DefaultTableManager(TableManager[JsonTableData]):
    type = "dictionary"

    def __init__(self, data: JsonTableData):
        self.data = data
        self.is_column_oriented = is_column_oriented(data)
        self.row_ids: list[int] | None = None

    def apply_formatting(
        self, format_mapping: FormatMapping | None
    ) -> TableManager[JsonTableData]:
        if not format_mapping:
            return self

        if isinstance(self.data, dict) and self.is_column_oriented:
            return DefaultTableManager(
                {
                    col: format_column(col, values, format_mapping)  # type: ignore
                    for col, values in self.data.items()
                }
            )
        if isinstance(self.data, (list, tuple)) and all(
            isinstance(item, dict) for item in self.data
        ):
            return DefaultTableManager(
                [
                    format_row(row, format_mapping)  # type: ignore
                    for row in self.data
                ]
            )
        return self

    def supports_filters(self) -> bool:
        return False

    def to_csv_str(
        self,
        format_mapping: FormatMapping | None = None,
        separator: str | None = None,
        decimal_comma: bool = False,
    ) -> str:
        import csv
        import io

        formatted = self.apply_formatting(format_mapping)
        rows = self._normalize_data(formatted.data)
        columns = self._get_column_names(max_rows=None)
        buf = io.StringIO()

        writer = csv.writer(
            buf, delimiter=separator or ",", lineterminator="\n"
        )
        writer.writerow(columns)
        positions = {col: i for i, col in enumerate(columns)}
        blank = [""] * len(columns)
        for row in rows:
            cells = blank.copy()
            for col, value in row.items():
                if value is not None:
                    cells[positions[col]] = _to_csv_cell(value, decimal_comma)
            writer.writerow(cells)
        return buf.getvalue()

    def to_json_str(
        self,
        format_mapping: FormatMapping | None = None,
        strict_json: bool = False,
        ensure_ascii: bool = True,
    ) -> str:
        del strict_json
        del ensure_ascii
        normalized = self._normalize_data(
            self.apply_formatting(format_mapping).data
        )
        return encode_json_str(SuperJson(normalized))

    def to_parquet(self) -> bytes:
        if isinstance(self.data, dict) and not self.is_column_oriented:
            return DefaultTableManager(
                self._normalize_data(self.data)
            ).to_parquet()
        # Sparse rows can introduce keys or non-null values after Polars' sample.
        return self._as_table_manager(infer_schema_length=None).to_parquet()

    def _padded_columns(self) -> dict[str, Sequence[Any]]:
        """Column-oriented data with every column padded to the row count.

        Shorter columns are padded with `None`, the same way the table is
        rendered and exported, so row indices are valid for every column.
        """
        num_rows = self.get_num_rows()
        return {
            col: (
                values
                if len(values) == num_rows
                else list(values) + [None] * (num_rows - len(values))
            )
            for col, values in cast(
                dict[str, Sequence[Any]], self.data
            ).items()
        }

    def select_rows(self, indices: list[int]) -> DefaultTableManager:
        if isinstance(self.data, dict):
            # Column major data
            if self.is_column_oriented:
                new_data: dict[Any, Any] = {
                    key: [value[i] for i in indices]
                    for key, value in self._padded_columns().items()
                }
                return DefaultTableManager(new_data)
            else:
                return DefaultTableManager(
                    self._normalize_data(self.data)
                ).select_rows(indices)
        # Row major data
        return DefaultTableManager([self.data[i] for i in indices])

    def select_columns(self, columns: list[str]) -> DefaultTableManager:
        # Column major data
        if isinstance(self.data, dict):
            new_data: dict[str, Any] = {
                key: self.data[key] for key in columns if key in self.data
            }
            return DefaultTableManager(new_data)
        # Row major data
        return DefaultTableManager(
            [
                {key: row.get(key) for key in columns}
                for row in self._normalize_data(self.data)
            ]
        )

    def has_cell(self, row: int, column: str) -> bool:
        if isinstance(self.data, (list, tuple)):
            record = self.data[row]
            return (
                column in record
                if isinstance(record, dict)
                else column == VALUE
            )
        if self.is_column_oriented:
            return column in self.data
        return column in (KEY, VALUE)

    def get_source_ids(self) -> list[int] | None:
        return self.row_ids

    def select_cells(self, cells: list[TableCoordinate]) -> list[TableCell]:
        if not cells:
            return []

        selected_cells: list[TableCell] = []
        if self.is_column_oriented:
            columns = self._padded_columns()
            for row_id, column_name in cells:
                selected_cells.append(
                    TableCell(
                        row=row_id,
                        column=column_name,
                        value=columns[column_name][int(row_id)],
                    )
                )
        elif isinstance(self.data, dict):
            rows_of_dict = list(self.data.items())
            for row_id, column_name in cells:
                value = (
                    rows_of_dict[int(row_id)][0]
                    if column_name == "key"
                    else rows_of_dict[int(row_id)][1]
                )
                selected_cells.append(
                    TableCell(row=row_id, column=column_name, value=value)
                )
        elif isinstance(self.data, (list, tuple)):
            rows_of_list = self.data
            for row_id, column_name in cells:
                row_index = int(row_id)
                if row_index < 0 or row_index > len(rows_of_list) - 1:
                    continue

                row = rows_of_list[row_index]
                if isinstance(row, dict) and column_name in row:
                    selected_cells.append(
                        TableCell(
                            row=row_id,
                            column=column_name,
                            value=row[column_name],
                        )
                    )
                elif not isinstance(row, list) and column_name == "value":
                    selected_cells.append(
                        TableCell(row=row_id, column=column_name, value=row)
                    )

        return selected_cells

    def drop_columns(self, columns: list[str]) -> DefaultTableManager:
        to_drop = set(columns)
        new_cols = [
            col for col in self.get_column_names() if col not in to_drop
        ]
        if isinstance(self.data, dict):
            return self.select_columns(new_cols)

        # Preserve null padding for preview columns without expanding every
        # row to include all late keys.
        defaults = dict.fromkeys(new_cols)
        return DefaultTableManager(
            [
                defaults | {k: v for k, v in row.items() if k not in to_drop}
                for row in self._normalize_data(self.data)
            ]
        )

    def take(self, count: int, offset: int) -> DefaultTableManager:
        if count < 0:
            raise ValueError("Count must be a positive integer")
        if offset < 0:
            raise ValueError("Offset must be a non-negative integer")

        page = slice(offset, offset + count)
        if isinstance(self.data, dict):
            if self.is_column_oriented:
                data = cast(
                    JsonTableData,
                    {
                        key: cast(list[Any], values)[page]
                        for key, values in self.data.items()
                    },
                )
            else:
                data = self._normalize_data(self.data)[page]
        else:
            data = self.data[page]
        result = DefaultTableManager(data)
        if self.row_ids is not None:
            result.row_ids = self.row_ids[page]
        return result

    def search(self, query: str) -> DefaultTableManager:
        query = query.lower()
        if isinstance(self.data, dict) and self.is_column_oriented:
            columns = self._padded_columns()
            indices = [
                i
                for i in range(self.get_num_rows())
                if any(
                    query in str(values[i]).lower()
                    for values in columns.values()
                )
            ]
            result = self.select_rows(indices)
        else:
            rows = self._normalize_data(self.data)
            indices = [
                i
                for i, row in enumerate(rows)
                if any(query in str(v).lower() for v in row.values())
            ]
            result = DefaultTableManager([rows[i] for i in indices])
        result.row_ids = self._source_indices(indices)
        return result

    def _source_indices(self, indices: list[int]) -> list[int]:
        if self.row_ids is None:
            return indices
        return [self.row_ids[i] for i in indices]

    def get_row_headers(self) -> FieldTypes:
        return []

    @functools.lru_cache(maxsize=5)  # noqa: B019
    def calculate_top_k_rows(
        self, column: ColumnName, k: int
    ) -> list[tuple[Any, int]]:
        column_names = self.get_column_names()
        if column not in column_names:
            raise ValueError(f"Column {column} not found in table.")

        grouped: dict[str, int] = defaultdict(int)
        if isinstance(self.data, dict):
            if self.is_column_oriented:
                # Handle column-oriented data
                for value in cast(list[Any], self.data[column]):
                    grouped[value] += 1
            else:
                # In this case, the data is a dict of key-value pairs
                # where the key is the row identifier and the value is the data
                for key, value in self.data.items():
                    if column == KEY:
                        grouped[key] += 1
                    elif column == VALUE:
                        grouped[value] += 1
        else:
            # Handle row-oriented data
            for row in self.data:
                if isinstance(row, dict) and column in row:
                    grouped[row[column]] += 1

        sorted_grouped = sorted(
            grouped.items(), key=lambda x: x[1], reverse=True
        )
        top_k = sorted_grouped[:k]

        return [(value, count) for value, count in top_k]

    def get_field_type(
        self, column_name: str
    ) -> tuple[FieldType, ExternalDataType]:
        del column_name
        return ("unknown", "object")

    # By default, don't provide any field types
    # so the frontend can infer them
    def get_field_types(self) -> FieldTypes:
        return []

    def _as_table_manager(
        self, *, infer_schema_length: int | None = 100
    ) -> TableManager[Any]:
        if DependencyManager.pandas.has():
            import pandas as pd

            return PandasTableManagerFactory.create()(pd.DataFrame(self.data))
        if DependencyManager.polars.has():
            import polars as pl

            if isinstance(self.data, dict) and not self.is_column_oriented:
                return PolarsTableManagerFactory.create()(
                    pl.DataFrame(self._normalize_data(self.data))
                )

            return PolarsTableManagerFactory.create()(
                pl.DataFrame(
                    cast(Any, self.data),
                    infer_schema_length=infer_schema_length,
                )
            )

        raise ValueError("No supported table libraries found.")

    def get_stats(self, column: str) -> ColumnStats:
        del column
        return ColumnStats()

    def get_bin_values(self, column: str, num_bins: int) -> list[BinValue]:
        del column, num_bins
        return []

    def get_num_rows(self, force: bool = True) -> int:
        del force
        if isinstance(self.data, dict):
            if self.is_column_oriented:
                # iterate on all columns to find longest
                return max(
                    (len(cast(list[Any], v)) for v in self.data.values()),
                    default=0,
                )
            else:
                return len(self.data)
        return len(self.data)

    def get_num_columns(self) -> int:
        return len(self.data) if isinstance(self.data, dict) else 1

    def get_column_names(self) -> list[str]:
        return self._get_column_names(max_rows=MAX_ROWS_TO_SCAN)

    def _get_column_names(self, *, max_rows: int | None) -> list[str]:
        if isinstance(self.data, dict):
            if not self.is_column_oriented:
                # i.e. the dict is a mapping of key-value pairs, not column-oriented data
                return [KEY, VALUE]
            return list(self.data.keys())

        if not self.data or not isinstance(self.data[0], dict):
            return ["value"]

        seen: dict[str, None] = {}
        for row in islice(self.data, max_rows):
            if isinstance(row, dict):
                for key in row:
                    seen.setdefault(key)

        return list(seen)

    def get_unique_column_values(
        self, column: str, *, limit: int | None = None
    ) -> list[str | int | float]:
        values = self._as_table_manager().get_unique_column_values(
            column, limit=limit
        )
        return sorted(values)

    def get_sample_values(self, column: str) -> list[Any]:
        return self._as_table_manager().get_sample_values(column)

    def sort_values(self, by: list[SortArgs]) -> DefaultTableManager:
        if not by:
            return self

        rows = (
            None
            if self.is_column_oriented
            else self._normalize_data(self.data)
        )
        columns = self._padded_columns() if rows is None else {}
        indices = list(range(self.get_num_rows()))
        # Stable sorts in reverse priority keep nulls last in either direction.
        for sort_arg in reversed(by):
            values = (
                columns[sort_arg.by]
                if rows is None
                else [row[sort_arg.by] for row in rows]
            )
            missing = [i for i in indices if values[i] is None]
            present = [i for i in indices if values[i] is not None]
            try:
                ordered = sorted(
                    present,
                    key=values.__getitem__,
                    reverse=sort_arg.descending,
                )
            except TypeError:
                ordered = sorted(
                    present,
                    key=lambda i: str(values[i]),
                    reverse=sort_arg.descending,
                )
            indices = ordered + missing

        result = (
            self.select_rows(indices)
            if rows is None
            else DefaultTableManager([rows[i] for i in indices])
        )
        result.row_ids = self._source_indices(indices)
        return result

    @staticmethod
    def is_type(value: Any) -> bool:
        return isinstance(value, (list, tuple, dict))

    @staticmethod
    def _normalize_data(data: JsonTableData) -> list[dict[str, Any]]:
        # If it is a dict of lists (column major),
        # convert to list of dicts (row major)
        if isinstance(data, dict) and is_column_oriented(data):
            # reshape column major
            #   { "col1": [1, 2, 3], "col2": [4, 5, 6], ... }
            # into row major
            #   [ {"col1": 1, "col2": 4}, {"col1": 2, "col2": 5 }, ...]
            column_values = data.values()
            column_names = list(data.keys())
            return [
                dict(zip(column_names, row_values, strict=False))
                for row_values in zip_longest(
                    *column_values,  # type: ignore[arg-type]
                    fillvalue=None,  # fills shorter rows with None
                )
            ]

        # If its a dictionary, convert to key-value pairs
        if isinstance(data, dict):
            return [{KEY: key, VALUE: value} for key, value in data.items()]

        # Assert that data is a list
        if not isinstance(data, (list, tuple)):
            raise ValueError(
                "data must be a list or tuple or a dict of lists."
            )

        # Handle empty data
        if len(data) == 0:
            return []

        # Handle single-column data
        if not isinstance(data[0], dict):
            if not isinstance(data[0], (str, int, float, bool, type(None))):
                raise ValueError(
                    "data must be a sequence of JSON-serializable types, or a "
                    "sequence of dicts."
                )

            # we're going to assume that data has the right shape, after
            # having checked just the first entry
            casted = cast(list[str | int | float | bool | MIME | None], data)
            return [{"value": datum} for datum in casted]
        # Sequence of dicts
        return cast(list[dict[str, Any]], data)


def is_column_oriented(
    data: JsonTableData,
) -> TypeGuard[dict[str, Sequence[object]]]:
    return isinstance(data, dict) and all(
        isinstance(value, (list, tuple)) for value in data.values()
    )


def _to_csv_cell(value: Any, decimal_comma: bool = False) -> str:
    if value is None:
        return ""
    if decimal_comma and isinstance(value, float):
        return str(value).replace(".", ",")
    if isinstance(value, (dict, list, tuple)):
        return str(encode_json_str(SuperJson(value)))
    return str(value)
