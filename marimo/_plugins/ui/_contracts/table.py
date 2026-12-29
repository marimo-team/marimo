# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, Literal, NotRequired

from marimo._plugins.ui._contracts.model import RPC, Description, ModelContract
from marimo._plugins.ui._impl.dataframes.transforms.types import FilterGroup
from marimo._plugins.ui._impl.tables.geometry_export import (
    GeometryExportColumn,
    GeometryExportErrorCode,
)
from marimo._plugins.ui._impl.tables.table_manager import (
    ColumnName,
    FieldTypes,
    RowId,
)
from marimo._plugins.ui._impl.utils.dataframe import (
    DelimitedOptions,
    DownloadOptions,
    JsonOptions,
)
from marimo._runtime.functions import EmptyArgs
from marimo._utils.typing import TypedDict

MaxColumnsNotProvided = Literal["inherit"]
MAX_COLUMNS_NOT_PROVIDED: MaxColumnsNotProvided = "inherit"

MaxColumnsType = int | None | MaxColumnsNotProvided


@dataclass(frozen=True)
class SortArgs:
    """One key in a multi-column sort."""

    by: Annotated[
        ColumnName,
        Description(
            "Column name. The table skips missing and geometry columns."
        ),
    ]
    descending: Annotated[
        bool,
        Description("Sort from high to low. False selects ascending order."),
    ]


@dataclass(frozen=True)
class SearchTableArgs:
    """Search parameters for one table view."""

    page_size: Annotated[int, Description("Maximum number of rows per page.")]
    page_number: Annotated[int, Description("Zero-based page number.")]
    query: Annotated[
        str | None,
        Description(
            "Search across columns after applying filters. Omit or use null or empty text to skip."
        ),
    ] = None
    sort: Annotated[
        list[SortArgs] | None,
        Description(
            "Sort keys in priority order. Omit or use null or an empty list to preserve the result order."
        ),
    ] = None
    filters: Annotated[
        FilterGroup | None,
        Description(
            "Keep rows that match this group. Omit or use null for no filters. The table skips unsupported conditions."
        ),
    ] = None
    limit: Annotated[
        int | None,
        Description(
            "Reserved. The table ignores this field. Use page_size to bound the result."
        ),
    ] = None
    max_columns: Annotated[
        int | MaxColumnsNotProvided | None,
        Description(
            "Maximum number of data columns to return. Omit or use 'inherit' for the configured limit. "
            "Use null for all columns. The table preserves the row ID column."
        ),
    ] = MAX_COLUMNS_NOT_PROVIDED


CellStyles = dict[RowId, dict[ColumnName, dict[str, Any]]]
CellHoverTexts = dict[RowId, dict[ColumnName, str | None]]


@dataclass(frozen=True)
class SearchTableResponse:
    """One page of rows that match the search."""

    data: Annotated[str, Description("Formatted rows encoded as JSON.")]
    total_rows: Annotated[
        int | Literal["too_many"],
        Description(
            "Matches across all pages. 'too_many' means the count is unavailable."
        ),
    ]
    cell_styles: Annotated[
        CellStyles | None,
        Description(
            "CSS properties by row ID and column name. Null if no style function is set."
        ),
    ] = None
    cell_hover_texts: Annotated[
        CellHoverTexts | None,
        Description(
            "Plain text by row ID and column name. Null means no hover text for the page or cell."
        ),
    ] = None
    raw_data: Annotated[
        str | None,
        Description(
            "Unformatted JSON for the same rows as data. Null if no column format is set."
        ),
    ] = None
    has_next_page: Annotated[
        bool | None,
        Description(
            "Whether a lazy table has another page. If null, use total_rows for pagination."
        ),
    ] = None
    row_ids: Annotated[
        list[int] | None,
        Description(
            "Source positions in page order for list or dictionary data. "
            "If null, use the stable row ID column when present, or the page offset plus the row index."
        ),
    ] = None


@dataclass(kw_only=True)
class TableViewArgs:
    """The search that defines the rows in one view."""

    search: Annotated[
        SearchTableArgs | None,
        Description(
            "Use the filters, query and sort across all pages. Omit or use null for the full table."
        ),
    ] = None


@dataclass
class GetRowIdsResponse:
    """Source rows for a select-all action. Check error before using the IDs."""

    row_ids: Annotated[
        list[int],
        Description(
            "Source row IDs. Empty on error or when all_rows is true."
        ),
    ]
    all_rows: Annotated[
        bool,
        Description(
            "True when the matches cover the dense range from zero to the row count minus one."
        ),
    ]
    error: Annotated[
        str | None,
        Description("Reason the row ID lookup failed. Null on success."),
    ] = None


# Dates and other non-JSON scalars in the kernel statistics arrive as text.
Statistic = float | str | None


class ColumnSummaryStats(TypedDict):
    """Column statistics. Unavailable statistics are null."""

    total: int | None
    nulls: int | None
    unique: int | None
    true: int | None
    false: int | None
    min: Statistic
    max: Statistic
    mean: Statistic
    median: Statistic
    std: Statistic
    p5: Statistic
    p25: Statistic
    p75: Statistic
    p95: Statistic


class ColumnBin(TypedDict):
    bin_start: Statistic
    bin_end: Statistic
    count: int


class ColumnValueCount(TypedDict):
    value: str
    count: int


class ColumnSummariesResponse(TypedDict):
    data: Annotated[
        str | None, Description("Fallback chart data URL when binning fails.")
    ]
    stats: Annotated[
        dict[ColumnName, ColumnSummaryStats],
        Description("Statistics by column name."),
    ]
    bin_values: Annotated[
        dict[ColumnName, list[ColumnBin]],
        Description("Histogram bins by column name."),
    ]
    value_counts: Annotated[
        dict[ColumnName, list[ColumnValueCount]],
        Description("Frequent strings by column name."),
    ]
    show_charts: Annotated[
        bool, Description("Whether to display summary charts.")
    ]
    is_disabled: Annotated[
        bool, Description("True when the view exceeds the summary row limit.")
    ]


@dataclass
class DownloadAsOptions:
    """Per-request export options chosen in the export dialog.

    Every field is optional. A `None` field keeps the widget's default for
    that setting.

    Args:
        separator (str, optional): Field separator for CSV output.
        encoding (str, optional): Text encoding for CSV and TSV output.
        decimal_comma (bool, optional): Use a comma as the decimal separator
            for floats. Decimal support depends on the dataframe library.
        ensure_ascii (bool, optional): Whether JSON output escapes
            non-ASCII characters.
    """

    separator: Annotated[str | None, Description("CSV field separator.")] = (
        None
    )
    encoding: Annotated[
        str | None, Description("CSV or TSV text encoding.")
    ] = None
    decimal_comma: Annotated[
        bool | None, Description("Use a decimal comma when supported.")
    ] = None
    ensure_ascii: Annotated[
        bool | None, Description("Escape non-ASCII characters in JSON.")
    ] = None

    def resolve(self, defaults: DownloadOptions) -> DownloadOptions:
        """Layer the request options over the widget defaults."""
        return DownloadOptions(
            delimited=DelimitedOptions(
                encoding=self.encoding or defaults.delimited.encoding,
                separator=self.separator or defaults.delimited.separator,
                decimal_comma=(
                    defaults.delimited.decimal_comma
                    if self.decimal_comma is None
                    else self.decimal_comma
                ),
            ),
            json=JsonOptions(
                ensure_ascii=(
                    defaults.json.ensure_ascii
                    if self.ensure_ascii is None
                    else self.ensure_ascii
                )
            ),
        )


@dataclass
class DownloadAsArgs(TableViewArgs):
    format: Annotated[
        Literal["csv", "tsv", "json", "parquet"], Description("File format.")
    ]
    options: Annotated[
        DownloadAsOptions | None,
        Description("Override export defaults for this file."),
    ] = None
    geometry_column: Annotated[
        str | None,
        Description("Geometry column to use when the source has several."),
    ] = None


@dataclass
class DownloadGeoJSONArgs(TableViewArgs):
    format: Annotated[Literal["geojson"], Description("File format.")]
    options: Annotated[
        DownloadAsOptions | None,
        Description("Override export defaults for this file."),
    ] = None
    geometry_column: Annotated[
        str | None,
        Description("Geometry column to use when the source has several."),
    ] = None


@dataclass
class DownloadAsResponse:
    url: Annotated[str, Description("File URL. Empty on failure.")] = ""
    filename: Annotated[
        str, Description("Suggested filename with extension.")
    ] = ""
    error: Annotated[
        str | None, Description("Failure message, or null on success.")
    ] = None
    missing_packages: Annotated[
        list[str] | None, Description("Packages needed to retry the request.")
    ] = None
    code: Annotated[
        GeometryExportErrorCode | None,
        Description("Geometry export failure category."),
    ] = None
    column: Annotated[str | None, Description("Name of the column.")] = None


class FormatEligibility(TypedDict):
    available: Annotated[
        bool, Description("Whether the source supports this format.")
    ]
    reason: Annotated[
        str | None, Description("Why the format is unavailable.")
    ]
    missing_packages: Annotated[
        list[str], Description("Packages needed to enable this format.")
    ]


class ExportMetadataResponse(TypedDict):
    geometry_columns: Annotated[
        list[GeometryExportColumn],
        Description("Geometry columns in the full source schema."),
    ]
    primary_geometry_column: Annotated[
        str | None,
        Description("Primary geometry declared by the source, if valid."),
    ]
    default_geometry_column: Annotated[
        str | None,
        Description(
            "Primary or sole geometry. Otherwise ask the user to choose."
        ),
    ]
    formats: Annotated[
        dict[str, FormatEligibility],
        Description("Availability by geometry-aware export format."),
    ]


@dataclass(frozen=True)
class GetSizeBytesResponse:
    size_bytes: Annotated[
        int | None,
        Description("Estimated size in bytes, or null when unknown."),
    ] = None


@dataclass
class GetDataUrlResponse:
    data_url: Annotated[
        str, Description("URL of the chart data for this view.")
    ]
    format: Annotated[
        Literal["csv", "json", "arrow"], Description("File format.")
    ]


@dataclass
class CalculateTopKRowsArgs(TableViewArgs):
    column: Annotated[ColumnName, Description("Name of the column.")]
    k: Annotated[
        int, Description("Maximum number of distinct values to return.")
    ]


@dataclass
class CalculateTopKRowsResponse:
    data: Annotated[
        list[tuple[Any, int]],
        Description(
            "Pairs of column values and their counts, most frequent first."
        ),
    ]


@dataclass
class PreviewColumnArgs(TableViewArgs):
    column: Annotated[ColumnName, Description("Name of the column.")]


class PreviewColumnResponse(TypedDict):
    chart_spec: Annotated[
        str | None, Description("Vega-Lite specification encoded as JSON.")
    ]
    chart_code: Annotated[
        str | None, Description("Python source for the chart.")
    ]
    error: Annotated[
        str | None, Description("Failure message, or null on success.")
    ]
    missing_packages: Annotated[
        list[str] | None, Description("Packages needed to retry the request.")
    ]
    stats: Annotated[
        ColumnSummaryStats | None,
        Description("Statistics for the requested column, if available."),
    ]


TableConfig = TypedDict(
    "TableConfig",
    {
        "label": Annotated[
            str | None, Description("Markdown label. Null hides the label.")
        ],
        "data": Annotated[
            str | list[dict[str, Any]],
            Description(
                "First page as JSON text or row objects. Lazy tables start with an empty list."
            ),
        ],
        "raw-data": NotRequired[
            Annotated[
                str,
                Description(
                    "Unformatted JSON for the first page. Absent when no column format is set."
                ),
            ]
        ],
        "total-rows": Annotated[
            int | Literal["too_many"],
            Description(
                "Rows before filtering. 'too_many' means the count is unavailable."
            ),
        ],
        "total-columns": Annotated[
            int,
            Description(
                "Number of data columns before the column limit. Zero for a lazy table before preview."
            ),
        ],
        "max-columns": Annotated[
            int | Literal["all"],
            Description(
                "Default column limit for search. 'all' removes the limit."
            ),
        ],
        "banner-text": Annotated[
            str,
            Description(
                "Notice about the column limit. Empty when there is no notice."
            ),
        ],
        "pagination": Annotated[
            bool,
            Description(
                "Show page controls. If false and the row count is known, the first page contains all rows."
            ),
        ],
        "page-size": Annotated[
            int, Description("Initial number of rows per page.")
        ],
        "field-types": NotRequired[
            Annotated[
                FieldTypes,
                Description(
                    "Columns in order as [name, [marimo type, source type]]. Absent when types are unavailable."
                ),
            ]
        ],
        "selection": NotRequired[
            Annotated[
                Literal["single", "multi", "single-cell", "multi-cell"],
                Description(
                    "Select rows with 'single' or 'multi', or cells with 'single-cell' or 'multi-cell'. Absence disables selection."
                ),
            ]
        ],
        "show-filters": Annotated[
            bool,
            Description(
                "Offer column filters when the data source supports them."
            ),
        ],
        "show-download": Annotated[
            bool, Description("Offer the data download menu.")
        ],
        "show-search": Annotated[
            bool, Description("Show the search box for this view.")
        ],
        "show-column-summaries": Annotated[
            bool | Literal["stats", "chart"],
            Description(
                "True requests statistics and charts where available. Use 'stats' or 'chart' for one kind, or false for neither."
            ),
        ],
        "show-data-types": Annotated[
            bool, Description("Show data types in column headers.")
        ],
        "show-page-size-selector": Annotated[
            bool,
            Description("Let the user change the number of rows per page."),
        ],
        "show-column-explorer": Annotated[
            bool, Description("Offer the column explorer for this table.")
        ],
        "show-chart-builder": Annotated[
            bool, Description("Offer the chart builder for this table.")
        ],
        "row-headers": Annotated[
            FieldTypes,
            Description(
                "Row index columns as [name, [marimo type, source type]]. Empty for an unindexed table."
            ),
        ],
        "freeze-columns-left": NotRequired[
            Annotated[
                list[str],
                Description(
                    "Column names to pin to the left edge. None by default."
                ),
            ]
        ],
        "freeze-columns-right": NotRequired[
            Annotated[
                list[str],
                Description(
                    "Column names to pin to the right edge. None by default."
                ),
            ]
        ],
        "hidden-columns": Annotated[
            list[str],
            Description(
                "Column names to hide initially. An empty list hides none."
            ),
        ],
        "text-justify-columns": NotRequired[
            Annotated[
                dict[str, Literal["left", "center", "right"]],
                Description(
                    "Text alignment overrides by column name. Other columns use the default alignment."
                ),
            ]
        ],
        "wrapped-columns": NotRequired[
            Annotated[
                list[str],
                Description(
                    "Names of columns that wrap long text. None by default."
                ),
            ]
        ],
        "column-widths": NotRequired[
            Annotated[
                dict[str, int],
                Description(
                    "Fixed widths in pixels by column name. Other columns fit their content."
                ),
            ]
        ],
        "header-tooltip": NotRequired[
            Annotated[
                dict[str, str],
                Description(
                    "Tooltip text by column name. Unlisted headers have no custom tooltip."
                ),
            ]
        ],
        "has-stable-row-id": Annotated[
            bool,
            Description(
                "If true, use the _marimo_row_id column to identify source rows after sorting or filtering."
            ),
        ],
        "cell-styles": NotRequired[
            Annotated[
                CellStyles,
                Description(
                    "CSS overrides for the first page by row ID and column name. Absent without a style function."
                ),
            ]
        ],
        "hover-template": NotRequired[
            Annotated[
                str,
                Description(
                    "Row tooltip template. Replace {{name}} with the visible column value. Cell text takes precedence."
                ),
            ]
        ],
        "cell-hover-texts": NotRequired[
            Annotated[
                CellHoverTexts,
                Description(
                    "First-page tooltip text by row ID and column name. Null suppresses the cell text."
                ),
            ]
        ],
        "lazy": Annotated[
            bool,
            Description(
                "Fetch the first page with search instead of reading it from data."
            ),
        ],
        "preload": Annotated[
            bool,
            Description(
                "For lazy tables, fetch the first page on mount. Otherwise wait for a preview request."
            ),
        ],
        "max-height": NotRequired[
            Annotated[
                int,
                Description(
                    "Maximum body height in pixels before vertical scrolling. Omit for no height limit."
                ),
            ]
        ],
    },
)


TableConfig.__doc__ = (
    "Initial page, column settings and controls available to each view."
)


class CellSelection(TypedDict):
    """A cell in the source table, independent of the current page."""

    rowId: Annotated[
        str,
        Description(
            "Nonnegative source row ID as a decimal string without leading zeros."
        ),
    ]
    columnName: Annotated[str, Description("Exact name of the source column.")]


class TableState(TypedDict):
    """The selection shared by all views of this table."""

    value: Annotated[
        list[str | int | CellSelection],
        Description(
            "Send source row IDs as integers or decimal strings for row selection, or coordinates for cell selection. "
            "Use an empty list to clear. Single modes accept at most one item. Duplicate or unknown entries are invalid."
        ),
    ]


TABLE_CONTRACT = ModelContract(
    id="marimo.ui.table.v1",
    summary="Display tabular data and select rows or cells.",
    description=(
        "Views share the selection. Each view keeps its own query, filters, sort order and page. "
        "Select by source row ID, even after a search. IDs are zero-based positions unless the source already supplies unique nonnegative integer IDs in _marimo_row_id. "
        "The table rejects writes when selection is disabled."
    ),
    config=TableConfig,
    state=TableState,
    rpcs={
        "search": RPC(
            args=SearchTableArgs,
            result=SearchTableResponse,
            summary="Search and paginate table rows.",
            description=(
                "The table applies filters, text search and sorting before it selects the page. "
                "Send the full search with each request. A search leaves the shared selection unchanged."
            ),
        ),
        "get_row_ids": RPC(
            args=TableViewArgs,
            result=GetRowIdsResponse,
            summary="Get row IDs across all pages of a view.",
            description=(
                "Pass the same search as the view. If all rows match, use all_rows instead of an explicit list. "
                "Check error when the count is unknown, the filtered subset exceeds one million rows or IDs are unavailable."
            ),
        ),
        "download_as": RPC(
            args=DownloadAsArgs,
            result=DownloadAsResponse,
            summary="Export unformatted rows.",
            description="Selected rows take precedence over the view. With no row selection or in cell mode, export all matching pages.",
        ),
        "download_geojson": RPC(
            args=DownloadGeoJSONArgs,
            result=DownloadAsResponse,
            summary="Export the selected rows or the filtered view as GeoJSON.",
            description="Use get_export_metadata to check availability and choose a geometry column.",
        ),
        "get_export_metadata": RPC(
            args=EmptyArgs,
            result=ExportMetadataResponse,
            summary="List geometry columns and available export formats.",
            description="Uses the entire source schema, including columns outside the preview.",
        ),
        "get_column_summaries": RPC(
            args=TableViewArgs,
            result=ColumnSummariesResponse,
            summary="Compute column statistics and charts across all matching rows.",
            description="Table settings and row limits determine which summaries are available.",
        ),
        "get_data_url": RPC(
            args=TableViewArgs,
            result=GetDataUrlResponse,
            summary="Get chart data across all matching rows.",
            description="The chart data includes nontrivial index columns for use as axes.",
        ),
        "calculate_top_k_rows": RPC(
            args=CalculateTopKRowsArgs,
            result=CalculateTopKRowsResponse,
            summary="Count frequent values for a column filter.",
            description="Ignores filters on this column and keeps the query and other filters.",
        ),
        "preview_column": RPC(
            args=PreviewColumnArgs,
            result=PreviewColumnResponse,
            summary="Preview a column across all matching rows.",
            description="Check error and missing_packages before displaying the chart.",
        ),
        "get_size_bytes": RPC(
            args=TableViewArgs,
            result=GetSizeBytesResponse,
            summary="Estimate the size of the current view.",
            description="Use this estimate to check download limits before exporting.",
        ),
    },
)
