# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, NotRequired

from marimo._plugins.ui._contracts.model import RPC, ModelContract
from marimo._plugins.ui._impl.dataframes.transforms.types import FilterGroup
from marimo._plugins.ui._impl.tables.table_manager import (
    ColumnName,
    FieldTypes,
    RowId,
)
from marimo._utils.typing import TypedDict

MaxColumnsNotProvided = Literal["inherit"]
MAX_COLUMNS_NOT_PROVIDED: MaxColumnsNotProvided = "inherit"

MaxColumnsType = int | None | MaxColumnsNotProvided


@dataclass(frozen=True)
class SortArgs:
    by: ColumnName
    descending: bool


@dataclass(frozen=True)
class SearchTableArgs:
    page_size: int
    page_number: int
    query: str | None = None
    sort: list[SortArgs] | None = None
    filters: FilterGroup | None = None
    limit: int | None = None
    max_columns: int | MaxColumnsNotProvided | None = MAX_COLUMNS_NOT_PROVIDED


CellStyles = dict[RowId, dict[ColumnName, dict[str, Any]]]


@dataclass(frozen=True)
class SearchTableResponse:
    data: str
    total_rows: int | Literal["too_many"]
    cell_styles: CellStyles | None = None
    # Mapping of rowId -> columnName -> hover text (plain string or None to suppress)
    cell_hover_texts: dict[RowId, dict[ColumnName, str | None]] | None = None
    # Unformatted data mirroring the same shape/page as `data`,
    # provided when format_mapping is applied.
    raw_data: str | None = None
    has_next_page: bool | None = None
    # Source positions for reordered pages without a dataframe index column.
    row_ids: list[int] | None = None


@dataclass(kw_only=True)
class TableViewArgs:
    search: SearchTableArgs | None = None


@dataclass
class GetRowIdsResponse:
    row_ids: list[int]
    all_rows: bool
    error: str | None = None


TableConfig = TypedDict(
    "TableConfig",
    {
        "label": str | None,
        "data": str | list[dict[str, Any]],
        "raw-data": NotRequired[str],
        "total-rows": int | Literal["too_many"],
        "total-columns": int,
        "max-columns": int | Literal["all"],
        "banner-text": str,
        "pagination": bool,
        "page-size": int,
        "field-types": NotRequired[FieldTypes],
        "selection": NotRequired[
            Literal["single", "multi", "single-cell", "multi-cell"]
        ],
        "show-filters": bool,
        "show-download": bool,
        "show-search": bool,
        "show-column-summaries": bool | Literal["stats", "chart"],
        "show-data-types": bool,
        "show-page-size-selector": bool,
        "show-column-explorer": bool,
        "show-chart-builder": bool,
        "row-headers": FieldTypes,
        "freeze-columns-left": NotRequired[list[str]],
        "freeze-columns-right": NotRequired[list[str]],
        "hidden-columns": list[str],
        "text-justify-columns": NotRequired[
            dict[str, Literal["left", "center", "right"]]
        ],
        "wrapped-columns": NotRequired[list[str]],
        "column-widths": NotRequired[dict[str, int]],
        "header-tooltip": NotRequired[dict[str, str]],
        "has-stable-row-id": bool,
        "cell-styles": NotRequired[CellStyles],
        "hover-template": NotRequired[str],
        "cell-hover-texts": NotRequired[
            dict[RowId, dict[ColumnName, str | None]]
        ],
        "lazy": bool,
        "preload": bool,
        "max-height": NotRequired[int],
    },
)


class CellSelection(TypedDict):
    rowId: str
    columnName: str


class TableState(TypedDict):
    value: list[str | int | CellSelection]


TABLE_CONTRACT = ModelContract(
    id="marimo.ui.table.v1",
    config=TableConfig,
    state=TableState,
    rpcs={
        "search": RPC(args=SearchTableArgs, result=SearchTableResponse),
        "get_row_ids": RPC(args=TableViewArgs, result=GetRowIdsResponse),
    },
)
