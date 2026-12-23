# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import functools
import json
import uuid
from asyncio import CancelledError
from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    Any,
    Final,
    Literal,
    TypedDict,
    cast,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

from narwhals.stable.v2.typing import IntoDataFrame

import marimo._output.data.data as mo_data
from marimo import _loggers
from marimo._data.models import BinValue, ColumnStats, ValueCount
from marimo._data.preview_column import get_column_preview_dataset
from marimo._dependencies.dependencies import DependencyManager
from marimo._messaging.mimetypes import KnownMimeType
from marimo._messaging.notification import ColumnPreview
from marimo._output.hypertext import is_non_interactive
from marimo._output.mime import MIME
from marimo._output.rich_help import mddoc
from marimo._plugins.core.web_component import JSONType
from marimo._plugins.ui._core.ui_element import UIElement
from marimo._plugins.ui._impl.charts.altair_transformer import _to_marimo_arrow
from marimo._plugins.ui._impl.dataframes.transforms.apply import (
    apply_transforms_to_df,
)
from marimo._plugins.ui._impl.dataframes.transforms.types import (
    FilterCondition,
    FilterGroup,
    FilterRowsTransform,
    TransformType,
    validate_operator_for_dtype,
)
from marimo._plugins.ui._impl.tables.format import FormatMapping
from marimo._plugins.ui._impl.tables.geometry import (
    GeometryColumnInfo,
    polars_geometry_cell_values,
)
from marimo._plugins.ui._impl.tables.geometry_export import (
    ExportMetadata,
    GeometryExportError,
    GeometryExportErrorCode,
    get_export_metadata,
    has_geometry_columns,
)
from marimo._plugins.ui._impl.tables.narwhals_table import NarwhalsTableManager
from marimo._plugins.ui._impl.tables.selection import (
    INDEX_COLUMN_NAME,
    add_selection_column,
)
from marimo._plugins.ui._impl.tables.table_manager import (
    ColumnName,
    FieldTypes,
    RowId,
    TableCell,
    TableCoordinate,
    TableManager,
)
from marimo._plugins.ui._impl.tables.utils import get_table_manager
from marimo._plugins.ui._impl.utils.dataframe import (
    DelimitedOptions,
    DownloadOptions,
    JsonOptions,
    ListOrTuple,
    TableData,
    download_as,
    get_bound_name,
)
from marimo._plugins.validators import (
    validate_no_integer_columns,
    validate_page_size,
)
from marimo._runtime.context.types import (
    ContextNotInitializedError,
    get_context,
)
from marimo._runtime.context.utils import get_mode
from marimo._runtime.functions import EmptyArgs, Function
from marimo._utils.hashable import is_hashable
from marimo._utils.methods import getcallable
from marimo._utils.narwhals_utils import (
    can_narwhalify_lazyframe,
    unwrap_narwhals_dataframe,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    import polars as pl
    from narwhals.stable.v2.typing import IntoLazyFrame

LOGGER = _loggers.marimo_logger()


class TableSearchError(Exception):
    def __init__(self, error: str):
        self.error = error
        super().__init__(error)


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

    separator: str | None = None
    encoding: str | None = None
    decimal_comma: bool | None = None
    ensure_ascii: bool | None = None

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
class DownloadAsArgs:
    format: Literal["csv", "tsv", "json", "parquet"]
    options: DownloadAsOptions | None = None
    geometry_column: str | None = None
    native_parquet: bool = False


@dataclass
class DownloadGeoJSONArgs:
    format: Literal["geojson"]
    options: DownloadAsOptions | None = None
    geometry_column: str | None = None


@dataclass
class DownloadAsResponse:
    url: str = ""
    filename: str = ""
    # Populated when the requested format's dependencies are missing (e.g.,
    # Parquet without pyarrow/pandas/polars). Mirrors the shape used by
    # ColumnPreview so the frontend can reuse its install-prompt flow.
    error: str | None = None
    missing_packages: list[str] | None = None
    code: GeometryExportErrorCode | None = None
    column: str | None = None


@dataclass
class ColumnSummariesArgs: ...


@dataclass
class ColumnSummaries:
    # If precomputed aggregations fail, we fallback to chart data
    data: JSONType | str
    stats: dict[ColumnName, ColumnStats]
    bin_values: dict[ColumnName, list[BinValue]]
    value_counts: dict[ColumnName, list[ValueCount]]
    show_charts: bool
    # Disabled because of too many columns/rows
    # This will show a banner in the frontend
    is_disabled: bool | None = None


ShowColumnSummaries = bool | Literal["stats", "chart"]


class TableDisplay(TypedDict, total=False):
    """Visibility options for `mo.ui.table` UI elements.

    All fields are optional; omitted fields fall back to the table's
    defaults. Build one and unpack it into one or more tables:

    ```python
    cfg = mo.ui.table.Display(show_search=False, show_download=False)
    mo.ui.table(data, **cfg)

    # Derive a variant; the original is unchanged
    mo.ui.table(other, **{**cfg, "show_column_summaries": False})
    ```

    Args:
        show_search (bool, optional): Whether to show the search bar.
        show_download (bool, optional): Whether to show the download button.
        show_column_summaries (bool | Literal["stats", "chart"], optional):
            Whether to show column summaries.
        show_data_types (bool, optional): Whether to show data type
            indicators in column headers.
    """

    show_search: bool
    show_download: bool
    show_column_summaries: ShowColumnSummaries
    show_data_types: bool


CHART_MAX_ROWS_STRING_VALUE_COUNTS = 20_000

DEFAULT_MAX_COLUMNS = 50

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
    # Page-relative row indices by source column, only sent on copy.
    copy_cells: dict[str, list[int]] | None = None
    geometry_copy_token: str | None = None


CellStyles = dict[RowId, dict[ColumnName, dict[str, Any]]]


@dataclass(frozen=True)
class SearchTableResponse:
    data: str
    total_rows: int | Literal["too_many"]
    cell_styles: CellStyles | None = None
    # Mapping of rowId -> columnName -> hover text (plain string or None to suppress)
    cell_hover_texts: dict[RowId, dict[ColumnName, str | None]] | None = None
    # Unformatted values for cells whose display differs from their value.
    raw_data: str | None = None
    geometry_copy_token: str | None = None
    has_next_page: bool | None = None


@dataclass(frozen=True)
class _TablePage:
    manager: TableManager[Any]
    has_next_page: bool | None = None


class GeometryPageCache:
    """Keep the exact Polars geometry shown in each recent preview."""

    MAX_PAGES = 4

    def __init__(self) -> None:
        self._pages: dict[
            str, tuple[pl.DataFrame, dict[str, GeometryColumnInfo]]
        ] = {}
        # The grid reuses its embedded first page when navigating back.
        self.initial_token: str | None = None

    def store(
        self, frame: pl.DataFrame, columns: dict[str, GeometryColumnInfo]
    ) -> str:
        token = uuid.uuid4().hex
        self._pages[token] = (frame[list(columns)], columns)
        if len(self._pages) > self.MAX_PAGES:
            oldest = next(
                key for key in self._pages if key != self.initial_token
            )
            del self._pages[oldest]
        return token

    def copy(
        self, token: str | None, copy_cells: dict[str, list[int]]
    ) -> SearchTableResponse:
        if not token or token not in self._pages:
            raise TableSearchError(
                "Geometry preview expired. Refresh the table and try again."
            )

        import polars as pl

        frame, columns = self._pages[token]
        try:
            rows: list[dict[str, str | None]] = [
                {} for _ in range(frame.height)
            ]
            for name, indices in copy_cells.items():
                info = columns.get(name)
                if info is None:
                    raise ValueError("Unknown geometry column.")
                if not indices:
                    continue
                if any(i < 0 or i >= frame.height for i in indices):
                    raise ValueError("Invalid row index for geometry copy.")
                values = polars_geometry_cell_values(
                    frame[name].gather(indices), info, preview=False
                )
                for i, value in zip(
                    indices, pl.select(values).to_series(), strict=True
                ):
                    rows[i][name] = value
            return SearchTableResponse(
                data="[]", total_rows=frame.height, raw_data=json.dumps(rows)
            )
        except BaseException as e:
            # Polars can raise native panics outside the Exception hierarchy.
            raise TableSearchError(str(e)) from e


def serialize_table_page(
    manager: TableManager[Any],
    format_mapping: FormatMapping | None,
    geometry_pages: GeometryPageCache,
) -> tuple[str, str | None, str | None]:
    if (
        isinstance(manager, NarwhalsTableManager)
        and manager.data.implementation.is_polars()
        and manager._geometry_columns
    ):
        frame = manager.as_frame().to_native()
        formatted = get_table_manager(frame).to_json_str(format_mapping)
        # Omitted cells fall back to their displayed values on the client.
        ordinary = [
            name
            for name in format_mapping or ()
            if name in frame.columns and name not in manager._geometry_columns
        ]
        raw = (
            get_table_manager(frame[ordinary]).to_json_str()
            if ordinary
            else None
        )
        return (
            formatted,
            raw,
            geometry_pages.store(frame, manager._geometry_columns),
        )
    formatted = manager.to_json_str(format_mapping)
    raw_data = manager.to_json_str() if format_mapping else None
    return formatted, raw_data, None


@dataclass(frozen=True)
class GetSizeBytesResponse:
    size_bytes: int | None = None


@dataclass
class GetRowIdsResponse:
    row_ids: list[int]
    all_rows: bool
    error: str | None = None


@dataclass
class GetDataUrlResponse:
    data_url: str | object
    format: Literal["csv", "json", "arrow"]


@dataclass
class CalculateTopKRowsArgs:
    column: ColumnName
    k: int


@dataclass
class CalculateTopKRowsResponse:
    data: list[tuple[str, int]]


@dataclass
class PreviewColumnArgs:
    column: ColumnName


def get_default_table_page_size() -> int:
    """Get the default number of rows to display in a table."""
    try:
        ctx = get_context()
    except ContextNotInitializedError:
        return 10
    else:
        return ctx.marimo_config.display.default_table_page_size


def get_default_table_max_columns() -> int:
    """Get the default maximum number of columns to display in a table."""
    try:
        ctx = get_context()
    except ContextNotInitializedError:
        return DEFAULT_MAX_COLUMNS
    else:
        return ctx.marimo_config.display.default_table_max_columns


_DATATYPE_TO_CATEGORY: dict[str, str] = {
    "string": "str",
    "boolean": "boolean",
    "integer": "number",
    "number": "number",
    "date": "temporal",
    "datetime": "temporal",
    "time": "temporal",
}


def _filters_reference_column(
    group: FilterGroup, target_column: ColumnName
) -> bool:
    """True if any condition in the tree targets `target_column`."""
    for child in group.children:
        if isinstance(child, FilterCondition):
            if child.column_id == target_column:
                return True
        elif isinstance(child, FilterGroup):
            if _filters_reference_column(child, target_column):
                return True
    return False


def _strip_filters_for_column(
    group: FilterGroup, target_column: ColumnName
) -> FilterGroup:
    """Recursively remove conditions referencing the target column."""
    valid_children: list[FilterCondition | FilterGroup] = []
    for child in group.children:
        if (
            isinstance(child, FilterCondition)
            and child.column_id == target_column
        ):
            continue
        elif isinstance(child, FilterGroup):
            stripped_child = _strip_filters_for_column(child, target_column)
            if stripped_child.children:
                valid_children.append(stripped_child)
        else:
            valid_children.append(child)
    return FilterGroup(
        type="group",
        operator=group.operator,
        children=tuple(valid_children),
        negate=group.negate,
    )


def _filter_valid_columns(
    group: FilterGroup,
    column_dtypes: Mapping[str, str],
) -> FilterGroup:
    """Recursively remove conditions on non-existent columns
    or with invalid operators for the column dtype."""
    valid_children: list[FilterCondition | FilterGroup] = []
    for child in group.children:
        if isinstance(child, FilterCondition):
            if child.column_id not in column_dtypes:
                continue
            if column_dtypes[child.column_id] == "geometry":
                LOGGER.warning(
                    "Ignoring filter on geometry column '%s'",
                    child.column_id,
                )
                continue
            category = _DATATYPE_TO_CATEGORY.get(
                column_dtypes[child.column_id], ""
            )
            if not validate_operator_for_dtype(child.operator, category):
                LOGGER.warning(
                    "Invalid operator '%s' for dtype '%s' on column '%s'",
                    child.operator,
                    column_dtypes[child.column_id],
                    child.column_id,
                )
                continue
            valid_children.append(child)
        elif isinstance(child, FilterGroup):
            filtered = _filter_valid_columns(child, column_dtypes)
            if filtered.children:
                valid_children.append(filtered)
    return FilterGroup(
        type="group",
        operator=group.operator,
        children=tuple(valid_children),
        negate=group.negate,
    )


@mddoc
class table(
    UIElement[
        list[str] | list[int] | list[dict[str, Any]],
        list[JSONType] | IntoDataFrame | list[TableCell],
    ]
):
    """A table component with selectable rows.

    Get the selected rows with `table.value`. The table data can be supplied as:

    1. a list of dicts, with one dict for each row, keyed by column names;
    2. a list of values, representing a table with a single column;
    3. a dict of lists, with one list for each column, keyed by column names;
    4. a dataframe (e.g., Polars, Pandas, PyArrow, Ibis, DuckDB).

    Examples:
        Create a table from a list of dicts, one for each row:

        ```python
        table = mo.ui.table(
            data=[
                {"first_name": "Michael", "last_name": "Scott"},
                {"first_name": "Dwight", "last_name": "Schrute"},
            ],
            label="Users",
        )
        ```

        Create a table from a list of values, as a single column:

        ```python
        table = mo.ui.table(
            data=["Michael Scott", "Dwight Schrute"],
            label="Users",
        )
        ```

        Create a table from a dict of lists, one list per column:

        ```python
        table = mo.ui.table(
            data={
                "first_name": ["Michael", "Dwight"],
                "last_name": ["Scott", "Schrute"],
            },
            label="Users",
        )
        ```

        Create a table from a dataframe:

        ```python
        # df is a Pandas or Polars dataframe
        table = mo.ui.table(
            data=df,
            # use pagination when your table has many rows
            pagination=True,
            label="Dataframe",
        )
        ```

        Create a table with format mapping:

        ```python
        # format_mapping is a dict keyed by column names,
        # with values as formatting functions or strings
        def format_name(name):
            return name.upper()


        table = mo.ui.table(
            data=[
                {"first_name": "Michael", "last_name": "Scott", "age": 45},
                {"first_name": "Dwight", "last_name": "Schrute", "age": 40},
            ],
            format_mapping={
                "first_name": format_name,  # Use callable to format first names
                "age": "{:.1f}".format,  # Use string format for age
            },
            label="Format Mapping",
        )
        ```

        Create a table with conditional cell formatting:

        ```python
        import random


        # rowId and columnName are strings.
        def style_cell(_rowId, _columnName, value):
            # Apply inline styling to the visible individual cells.
            return {
                "backgroundColor": "lightcoral"
                if value < 4
                else "cornflowerblue",
                "color": "white",
                "fontStyle": "italic",
            }


        table = mo.ui.table(
            data=[random.randint(0, 10) for x in range(200)],
            style_cell=style_cell,
        )
        table
        ```

        Create a table with per-cell hover text (plain text only):

        ```python
        import random


        # rowId and columnName are strings.
        def hover_cell(rowId, columnName, value):
            # Compute a short plain-text title for the visible individual cells.
            return f"Row {rowId} — {columnName}: {value}"


        table = mo.ui.table(
            data=[random.randint(0, 10) for _ in range(200)],
            hover_template=hover_cell,
        )
        table
        ```

        In each case, access the table data with `table.value`.

    Attributes:
        value (Union[List[JSONType], IntoDataFrame]): The selected rows, in the same format
            as the original data, or None if no selection.
        data (Union[List[JSONType], IntoDataFrame]): The original table data.

    Args:
        data (Union[List[Union[str, int, float, bool, MIME, None]], List[Dict[str, JSONType]], Dict[str, List[JSONType]], IntoDataFrame]):
            Values can be primitives (`str`, `int`, `float`, `bool`, or `None`) or marimo elements:
            e.g. `mo.ui.button(...)`, `mo.md(...)`, `mo.as_html(...)`, etc. Data can be passed in many ways:
            - as dataframes: a pandas dataframe, a polars dataframe
            - as rows: a list of dicts, where each dict represents a row in the table
            - as columns: a dict keyed by column names, where the value of each entry is a list representing a column
            - as a single column: a list of values
        pagination (bool, optional): Whether to paginate; if False, all rows will be shown.
            Defaults to True when above 10 rows, False otherwise.
        selection (Literal["single", "multi", "single-cell", "multi-cell"], optional): 'single' or 'multi' to enable row selection,
            'single-cell' or 'multi-cell' to enable cell selection
            or None to disable. Defaults to "multi".
        initial_selection (Union[List[int], List[tuple[str, str]], optional): Indices of the rows you want selected by default.
        page_size (int, optional): The number of rows to show per page. Defaults to 10.
        show_column_summaries (Union[bool, Literal["stats", "chart"]], optional): Whether to show column summaries.
            Defaults to True when the table has less than 40 columns and at least 10 rows, False otherwise.
            If "stats", only show stats. If "chart", only show charts.
        show_data_types (bool, optional): Whether to show data types of columns in the table header.
            Defaults to True.
        show_download (bool, optional): Whether to show the download button.
            Defaults to True for dataframes, False otherwise.
        show_search (bool, optional): Whether to show the search bar.
            Defaults to True.
        format_mapping (Dict[str, Union[str, Callable[..., Any]]], optional): A mapping from
            column names to formatting strings or functions.
        freeze_columns_left (Sequence[str], optional): List of column names to freeze on the left.
        freeze_columns_right (Sequence[str], optional): List of column names to freeze on the right.
        hidden_columns (Sequence[str], optional): List of column names to hide. Mutually exclusive with `visible_columns`.
        visible_columns (Sequence[str], optional): List of column names to show. All other columns will be hidden. Mutually exclusive with `hidden_columns`.
        text_justify_columns (Dict[str, Literal["left", "center", "right"]], optional):
            Dictionary of column names to text justification options: left, center, right.
        wrapped_columns (List[str], optional): List of column names to wrap.
        column_widths (Dict[str, int], optional): Mapping of column name to
            fixed pixel width. Listed columns render at exactly that width;
            unlisted columns size to their content.
        header_tooltip (Dict[str, str], optional): Mapping from column names to tooltip text on the column header.
        label (str, optional): Markdown label for the element. Defaults to "".
        on_change (Callable[[Union[List[JSONType], Dict[str, List[JSONType]], IntoDataFrame, List[TableCell]]], None], optional):
            Optional callback to run when this element's value changes.
        style_cell (Callable[[str, str, Any], Dict[str, Any]], optional): A function that takes the row id, column name and value and returns a dictionary of CSS styles.
        hover_template (Union[str, Callable[[str, str, Any], str]], optional):
            Either a string template applied at the row level, or a callable
            that computes plain-text hover titles for individual visible cells.
            When a callable is provided, values are computed per page in Python
            and passed to the frontend; native HTML `title` is used for display.
            Plain text only is supported.
        max_columns (int, optional): Maximum number of columns to display. Defaults to the
            configured default_table_max_columns (50 by default). Set to None to show all columns.
        max_height (int, optional): Maximum height of the table body in pixels. When set,
            the table becomes vertically scrollable and the header will be made sticky
            in the UI to remain visible while scrolling. Defaults to None.
        label (str, optional): A descriptive name for the table. Defaults to "".
    """

    Display = TableDisplay

    _name: Final[str] = "marimo-table"

    @staticmethod
    def lazy(
        data: IntoLazyFrame,
        *,
        page_size: int | None = None,
        preload: bool = False,
    ) -> table:
        """
        Create a table from a lazy dataframe (e.g., Polars LazyFrame, Ibis Table, DuckDB Relation).

        This won't load the data into memory until requested by the user.
        Pagination is supported; selection is not.

        Pages are queried independently. For consistent results, sort by a unique
        key and keep the source unchanged.

        Args:
            data (IntoLazyFrame): The data to display.
            page_size (int, optional): The number of rows to show per page.
            preload (bool, optional): Whether to load the first page of data
                without user confirmation. Defaults to False.
        """

        if not can_narwhalify_lazyframe(data):
            raise ValueError(
                "data must be a Polars LazyFrame, Ibis Table, or DuckDBRelation. Got: "
                + type(data).__name__
            )

        if page_size is None:
            page_size = get_default_table_page_size()

        return table(
            data=data,
            pagination=True,
            selection=None,
            initial_selection=None,
            page_size=page_size,
            show_column_summaries=False,
            show_download=False,
            format_mapping=None,
            freeze_columns_left=None,
            freeze_columns_right=None,
            text_justify_columns=None,
            wrapped_columns=None,
            column_widths=None,
            label="",
            on_change=None,
            style_cell=None,
            max_columns=MAX_COLUMNS_NOT_PROVIDED,
            _internal_column_charts_row_limit=None,
            _internal_summary_row_limit=None,
            _internal_total_rows="too_many",
            _internal_lazy=True,
            _internal_preload=preload,
        )

    def __init__(
        self,
        data: ListOrTuple[str | int | float | bool | MIME | None]
        | ListOrTuple[dict[str, JSONType]]
        | dict[str, ListOrTuple[JSONType]]
        | list[dict[str, Any]]
        | dict[str, list[Any]]
        | IntoDataFrame
        | IntoLazyFrame,
        pagination: bool | None = None,
        selection: Literal["single", "multi", "single-cell", "multi-cell"]
        | None = "multi",
        initial_selection: list[int] | list[tuple[str, str]] | None = None,
        page_size: int | None = None,
        show_column_summaries: ShowColumnSummaries | None = None,
        show_data_types: bool = True,
        format_mapping: dict[str, str | Callable[..., Any]] | None = None,
        freeze_columns_left: Sequence[str] | None = None,
        freeze_columns_right: Sequence[str] | None = None,
        text_justify_columns: dict[str, Literal["left", "center", "right"]]
        | None = None,
        wrapped_columns: list[str] | None = None,
        column_widths: dict[str, int] | None = None,
        hidden_columns: Sequence[str] | None = None,
        visible_columns: Sequence[str] | None = None,
        header_tooltip: dict[str, str] | None = None,
        show_download: bool = True,
        max_columns: MaxColumnsType = MAX_COLUMNS_NOT_PROVIDED,
        *,
        show_search: bool = True,
        label: str = "",
        on_change: Callable[
            [
                list[JSONType]
                | dict[str, ListOrTuple[JSONType]]
                | IntoDataFrame
                | list[TableCell]
            ],
            None,
        ]
        | None = None,
        style_cell: Callable[[str, str, Any], dict[str, Any]] | None = None,
        hover_template: str | Callable[[str, str, Any], str] | None = None,
        max_height: int | None = None,
        # The _internal_* arguments are for overriding and unit tests
        # table should take the value unconditionally
        _internal_column_charts_row_limit: int | None = None,
        _internal_summary_row_limit: int | None = None,
        _internal_total_rows: int | Literal["too_many"] | None = None,
        _internal_lazy: bool = False,
        _internal_preload: bool = False,
    ) -> None:
        if page_size is None:
            page_size = self.default_page_size

        validate_no_integer_columns(data)
        validate_page_size(page_size)
        self._lazy = _internal_lazy
        self._page_size = page_size
        self._max_columns: int | None = None
        max_columns_arg: int | str

        has_stable_row_id = False
        if selection is not None:
            data, has_stable_row_id = add_selection_column(data)
        self._has_stable_row_id = has_stable_row_id

        # The original data passed in
        self._data = data
        # Holds the original data
        self._manager = get_table_manager(data)

        # Handle max_columns: use config default if not provided, None means "all"
        if max_columns == MAX_COLUMNS_NOT_PROVIDED:
            self._max_columns = get_default_table_max_columns()
            max_columns_arg = self._max_columns
        elif max_columns is None:
            self._max_columns = None
            max_columns_arg = "all"
        else:
            self._max_columns = max_columns
            max_columns_arg = max_columns

        if _internal_total_rows is not None:
            total_rows = _internal_total_rows
        else:
            num_rows = self._manager.get_num_rows(force=True)
            total_rows = num_rows if num_rows is not None else "too_many"

        # Most recent filter/query state from the frontend; used to rescope
        # filter-aware computations like top-K. None until the first _search call.
        self._current_filters: FilterGroup | None = None
        self._current_query: str | None = None

        # Set the default value for show_column_summaries,
        # if it is not set by the user
        if show_column_summaries is None:
            # cast to bool --- comparison come back as a NumPy bool
            show_column_summaries = bool(
                (
                    self._manager.get_num_columns()
                    <= TableManager.DEFAULT_SUMMARY_CHARTS_COLUMN_LIMIT
                )
                and (
                    total_rows == "too_many"
                    or total_rows
                    >= TableManager.DEFAULT_SUMMARY_CHARTS_MINIMUM_ROWS
                )
            )
        self._show_column_summaries: ShowColumnSummaries = (
            show_column_summaries
        )

        if _internal_column_charts_row_limit is not None:
            self._column_charts_row_limit = _internal_column_charts_row_limit
        else:
            self._column_charts_row_limit = (
                TableManager.DEFAULT_SUMMARY_CHARTS_ROW_LIMIT
            )

        if _internal_summary_row_limit is not None:
            self._column_summary_row_limit = _internal_summary_row_limit
        else:
            self._column_summary_row_limit = (
                TableManager.DEFAULT_SUMMARY_STATS_ROW_LIMIT
            )

        app_mode = get_mode()
        # Some panels are not as useful in non-edit mode and require an external dependency
        show_column_explorer = app_mode == "edit" or app_mode == "run"
        show_chart_builder = app_mode == "edit"

        show_page_size_selector = True
        if (isinstance(total_rows, int) and total_rows <= 5) or _internal_lazy:
            show_page_size_selector = False

        # Holds the data after user searching from original data
        # (searching operations include query, sort, filter, etc.)
        self._searched_manager = self._manager
        # Holds the data after user selecting from the component
        self._selected_manager: TableManager[Any] | list[TableCell] | None = (
            None
        )

        self._selection = selection
        self._has_any_selection = False
        # Either a list of int (for selection "single" or "multiple")
        # Or a list of dict (for selection "single-cell" or "multi-cell")
        initial_value: list[Any] = []
        if initial_selection and self._manager.supports_selection():
            if (selection in ["single", "single-cell"]) and len(
                initial_selection
            ) > 1:
                raise ValueError(
                    "For single selection mode, initial_selection can only contain one row index"
                )
            try:
                if selection in ["single-cell", "multi-cell"]:
                    coordinates: list[TableCoordinate] = []
                    for v in initial_selection:
                        if not isinstance(v, tuple) or len(v) != 2:
                            raise TypeError(
                                "initial_selection must be a list of tuples for cell selection"
                            )
                        coordinates.append(
                            TableCoordinate(row_id=v[0], column_name=v[1])
                        )
                    if coordinates:
                        self._selected_manager = (
                            self._searched_manager.select_cells(coordinates)
                        )
                else:
                    indexes: list[int] = []
                    for v in initial_selection:
                        if not isinstance(v, int):
                            raise TypeError(
                                "initial_selection must be a list of integers for row selection"
                            )
                        indexes.append(v)
                    self._selected_manager = (
                        self._searched_manager.select_rows(indexes)
                    )
            except IndexError as e:
                raise IndexError(
                    "initial_selection contains invalid row indices"
                ) from e

            initial_value = (
                initial_selection
                if all(isinstance(v, int) for v in initial_selection)
                else [
                    {"rowId": v[0], "columnName": v[1]}
                    for v in initial_selection
                    if isinstance(v, tuple)
                ]
            )
            self._has_any_selection = True

        # We will need this when calling table manager's to_json_str()
        self._format_mapping = format_mapping

        if pagination is False and total_rows != "too_many":
            page_size = total_rows
        # pagination defaults to True if there are more than page_size rows
        if pagination is None:
            if total_rows == "too_many" or total_rows > page_size:
                pagination = True
            else:
                pagination = False

        self._style_cell = style_cell
        # Store hover callable vs string template separately
        self._hover_cell: Callable[[str, str, Any], str] | None = None
        self._hover_template: str | None = None
        if isinstance(hover_template, str):
            self._hover_template = hover_template
        elif callable(hover_template):
            self._hover_cell = hover_template

        search_result_styles: CellStyles | None = None
        search_result_hover_texts: (
            dict[RowId, dict[ColumnName, str | None]] | None
        ) = None
        search_result_data: JSONType = []
        search_result_raw_data: str | None = None
        self._geometry_pages = GeometryPageCache()
        field_types: FieldTypes | None = None
        num_columns = 0
        row_headers = self._manager.get_row_headers()

        if not _internal_lazy:
            # Search first page
            search_result = self._search(
                SearchTableArgs(
                    page_size=page_size,
                    page_number=0,
                    query=None,
                    sort=None,
                    filters=None,
                )
            )
            search_result_styles = search_result.cell_styles
            search_result_data = search_result.data
            search_result_raw_data = search_result.raw_data
            self._geometry_pages.initial_token = (
                search_result.geometry_copy_token
            )
            search_result_hover_texts = search_result.cell_hover_texts

            # Validate column configurations
            column_names_set = set(self._manager.get_column_names())
            num_columns = len(column_names_set)
            row_header_names_set = {name for name, _ in row_headers}
            _validate_frozen_columns(
                freeze_columns_left,
                freeze_columns_right,
                column_names_set,
                row_header_names_set,
            )
            _validate_column_visibility(
                hidden_columns,
                visible_columns,
                column_names_set,
                row_header_names_set,
            )
            _validate_column_formatting(
                text_justify_columns, wrapped_columns, column_names_set
            )
            _validate_column_widths(column_widths, column_names_set)
            _validate_header_tooltip(header_tooltip, column_names_set)

            field_types = self._manager.get_field_types()

        hidden_columns_list: list[str] = []
        if hidden_columns:
            hidden_columns_list = list(
                dict.fromkeys(hidden_columns)
            )  # Remove duplicates while preserving order
        elif visible_columns:
            visible_columns_set = set(visible_columns)
            hidden_columns_list = [
                col
                for col in self._manager.get_column_names()
                if col not in visible_columns_set
            ]

        super().__init__(
            component_name=table._name,
            label=label,
            initial_value=initial_value,
            args={
                "data": search_result_data,
                "raw-data": search_result_raw_data,
                "geometry-copy-token": self._geometry_pages.initial_token,
                "total-rows": total_rows,
                "total-columns": num_columns,
                "max-columns": max_columns_arg,
                "banner-text": self._get_banner_text(),
                "pagination": pagination,
                "page-size": page_size,
                "field-types": field_types or None,
                "selection": (
                    selection if self._manager.supports_selection() else None
                ),
                "show-filters": self._manager.supports_filters(),
                "show-download": show_download
                and self._manager.supports_download(),
                "show-search": show_search,
                "show-column-summaries": show_column_summaries,
                "show-data-types": show_data_types,
                "show-page-size-selector": show_page_size_selector,
                "show-column-explorer": show_column_explorer,
                "show-chart-builder": show_chart_builder,
                "row-headers": row_headers,
                "freeze-columns-left": freeze_columns_left,
                "freeze-columns-right": freeze_columns_right,
                "hidden-columns": hidden_columns_list,
                "text-justify-columns": text_justify_columns,
                "wrapped-columns": wrapped_columns,
                "column-widths": column_widths,
                "header-tooltip": header_tooltip,
                "has-stable-row-id": self._has_stable_row_id,
                "cell-styles": search_result_styles,
                "hover-template": self._hover_template,
                "cell-hover-texts": search_result_hover_texts,
                "lazy": _internal_lazy,
                "preload": _internal_preload,
                "max-height": int(max_height)
                if max_height is not None
                else None,
            },
            on_change=on_change,
            functions=(
                Function(
                    name="download_as",
                    arg_cls=DownloadAsArgs,
                    function=self._download_as,
                ),
                Function(
                    name="download_geojson",
                    arg_cls=DownloadGeoJSONArgs,
                    function=self._download_geojson,
                ),
                Function(
                    name="get_export_metadata",
                    arg_cls=EmptyArgs,
                    function=self._get_export_metadata,
                ),
                Function(
                    name="get_column_summaries",
                    arg_cls=ColumnSummariesArgs,
                    function=self._get_column_summaries,
                ),
                Function(
                    name="search",
                    arg_cls=SearchTableArgs,
                    function=self._search,
                ),
                Function(
                    name="get_row_ids",
                    arg_cls=EmptyArgs,
                    function=self._get_row_ids,
                ),
                Function(
                    name="get_data_url",
                    arg_cls=EmptyArgs,
                    function=self._get_data_url,
                ),
                Function(
                    name="calculate_top_k_rows",
                    arg_cls=CalculateTopKRowsArgs,
                    function=self._calculate_top_k_rows,
                ),
                Function(
                    name="preview_column",
                    arg_cls=PreviewColumnArgs,
                    function=self._preview_column,
                ),
                Function(
                    name="get_size_bytes",
                    arg_cls=EmptyArgs,
                    function=self._get_size_bytes,
                ),
            ),
        )

    @property
    def data(self) -> TableData:
        """Get the original table data.

        Returns:
            TableData: The original data passed to the table constructor, in its
                original format (list, dict, dataframe, etc.).
        """
        return self._data

    def _get_banner_text(self) -> str:
        if self._lazy:
            return ""

        total_columns = self._manager.get_num_columns()
        if self._max_columns is not None and total_columns > self._max_columns:
            return (
                f"Only showing {self._max_columns} of {total_columns} columns."
            )
        return ""

    def _convert_value(
        self, value: list[int] | list[str] | list[dict[str, Any]]
    ) -> list[JSONType] | IntoDataFrame | list[TableCell]:
        if self._selection is None:
            return cast(list[JSONType], None)

        if self._selection in ["single-cell", "multi-cell"]:
            coordinates = [
                TableCoordinate(row_id=v["rowId"], column_name=v["columnName"])
                for v in value
                if isinstance(v, dict) and "rowId" in v and "columnName" in v
            ]
            self._has_any_selection = len(coordinates) > 0
            return self._searched_manager.select_cells(coordinates)  # type: ignore
        else:
            indices = [int(v) for v in value if isinstance(v, (int, str))]
            self._has_any_selection = len(indices) > 0
            if self._has_stable_row_id:
                # Search across the original data
                self._selected_manager = self._manager.select_rows(
                    indices
                ).drop_columns([INDEX_COLUMN_NAME])
            else:
                self._selected_manager = self._searched_manager.select_rows(
                    indices
                )
            return unwrap_narwhals_dataframe(self._selected_manager.data)  # type: ignore[no-any-return]

    def _get_size_bytes(self, args: EmptyArgs) -> GetSizeBytesResponse:
        del args
        manager = self._searched_manager or self._manager
        return GetSizeBytesResponse(size_bytes=manager.estimate_size_bytes())

    def _get_export_metadata(self, args: EmptyArgs) -> ExportMetadata:
        del args
        return get_export_metadata(self._manager)

    def _download_as(self, args: DownloadAsArgs) -> DownloadAsResponse:
        return self._download(args)

    def _download_geojson(
        self, args: DownloadGeoJSONArgs
    ) -> DownloadAsResponse:
        return self._download(args)

    def _download(
        self, args: DownloadAsArgs | DownloadGeoJSONArgs
    ) -> DownloadAsResponse:
        """Download the table data in the specified format.

        For cell-selection modes ("single-cell"/"multi-cell"), selection is
        ignored and the current searched/filtered view is downloaded. For
        row-selection modes, downloads selected rows if any, otherwise the
        current searched/filtered view. Raw data is downloaded without any
        formatting applied.

        When a requested format requires a package that isn't installed
        (e.g., Parquet without pyarrow/pandas/polars), returns a
        `DownloadAsResponse` with `error` and `missing_packages`
        populated instead of raising. The frontend uses this to prompt the
        user to install the dependency and retry.

        Args:
            args (DownloadAsArgs | DownloadGeoJSONArgs): The requested
                format and optional per-request export options.

        Returns:
            DownloadAsResponse: Either a success response with `url` and
                `filename` populated, or a missing-packages response with
                `error` and `missing_packages` populated when the
                format's dependencies are not available.

        Raises:
            NotImplementedError: If the current selection resolves to
                something other than a `TableManager` (e.g., a raw list
                of `TableCell` from cell-selection modes).
        """
        # Short-circuit ordinary Parquet when no parquet-capable lib is importable.
        if args.format == "parquet" and not has_geometry_columns(
            self._manager
        ):
            has_polars = DependencyManager.polars.has()
            has_pandas = DependencyManager.pandas.has()
            has_pyarrow = DependencyManager.pyarrow.has()

            if not (has_polars or (has_pandas and has_pyarrow)):
                # if pandas is installed and pyarrow is not, prompt to install pyarrow
                if has_pandas:
                    return DownloadAsResponse(
                        error=(
                            "Parquet export requires pyarrow. "
                            "Please install pyarrow to enable parquet export."
                        ),
                        missing_packages=["pyarrow"],
                    )
                else:  # else prompt polars
                    return DownloadAsResponse(
                        error=(
                            "Parquet export requires a DataFrame library. "
                            "We recommend polars."
                        ),
                        missing_packages=["polars"],
                    )

        # For cell-selection modes, ignore selection and download from the
        # searched/filtered view. For row-selection modes, preserve existing
        # behavior: download selected rows if any, otherwise the searched view.
        manager_candidate: TableManager[Any] | list[TableCell]
        if self._selection in ["single-cell", "multi-cell"]:
            LOGGER.info(
                "Cell selection downloads aren't supported; downloading all data."
            )
            manager_candidate = self._searched_manager
        else:
            manager_candidate = (
                self._selected_manager
                if self._selected_manager and self._has_any_selection
                else self._searched_manager
            )

        if isinstance(manager_candidate, TableManager):
            bound_filename = get_bound_name(self._id)

            options = (args.options or DownloadAsOptions()).resolve(
                DownloadOptions()
            )
            try:
                url, filename = download_as(
                    manager_candidate,
                    args.format,
                    drop_marimo_index=True,
                    options=options,
                    filename=bound_filename,
                    geometry_column=args.geometry_column,
                    native_parquet=(
                        isinstance(args, DownloadAsArgs)
                        and args.native_parquet
                    ),
                )
            except GeometryExportError as e:
                return DownloadAsResponse(
                    error=str(e),
                    code=e.code,
                    column=e.column,
                    missing_packages=e.missing_packages,
                )
            except BaseException as error:
                if isinstance(
                    error,
                    (
                        KeyboardInterrupt,
                        SystemExit,
                        GeneratorExit,
                        CancelledError,
                    ),
                ):
                    raise
                LOGGER.exception("Table download failed")
                return DownloadAsResponse(error=str(error))
            return DownloadAsResponse(url=url, filename=filename)
        else:
            raise NotImplementedError(
                "Download is not supported for this table format."
            )

    def _get_column_summaries(
        self, args: ColumnSummariesArgs
    ) -> ColumnSummaries:
        """Get statistical summaries for each column in the table.

        Calculates summaries like null counts, min/max values, unique counts, etc.
        for each column. Summaries are only calculated if the total number of rows
        is below the column summary row limit.

        Args:
            args (ColumnSummariesArgs): Arguments specifying whether to precompute
                the column summaries and bin values.

        Returns:
            ColumnSummaries: Object containing column summaries and chart data.
                If summaries are disabled or row limit is exceeded, returns empty
                summaries with is_disabled flag set appropriately.
        """
        del args

        show_column_summaries = self._show_column_summaries

        if not show_column_summaries:
            return ColumnSummaries(
                data=None,
                stats={},
                bin_values={},
                value_counts={},
                # This is not 'disabled' because of too many rows
                # so we don't want to display the banner
                is_disabled=False,
                show_charts=False,
            )

        total_rows = self._searched_manager.get_num_rows(force=True) or 0

        # Avoid expensive column summaries calculation by setting a upper limit
        # if we are above the limit, we hide the column summaries
        if total_rows > self._column_summary_row_limit:
            return ColumnSummaries(
                data=None,
                stats={},
                bin_values={},
                value_counts={},
                is_disabled=True,
                show_charts=False,
            )

        # If we are above the limit to show charts,
        # or if we are in stats-only mode,
        # we don't show charts
        show_charts = (
            self._show_column_summaries != "stats"
            and total_rows <= self._column_charts_row_limit
        )

        # Get column stats if not chart-only mode
        should_get_stats = show_column_summaries != "chart"
        stats: dict[ColumnName, ColumnStats] = {}

        chart_data = None
        bin_values: dict[ColumnName, list[BinValue]] = {}
        value_counts: dict[ColumnName, list[ValueCount]] = {}
        data = self._searched_manager

        DEFAULT_BIN_SIZE = 9
        DEFAULT_VALUE_COUNTS_SIZE = 15

        bin_aggregation_failed = False
        cols_to_drop = []

        for column in self._manager.get_column_names():
            statistic = None
            if should_get_stats:
                try:
                    statistic = self._searched_manager.get_stats(column)
                    stats[column] = statistic
                except BaseException:
                    # Catch-all: some libraries like Polars have bugs and raise
                    # BaseExceptions, which shouldn't crash the kernel
                    LOGGER.warning("Failed to get stats for column %s", column)

            if show_charts:
                if not should_get_stats:
                    LOGGER.warning(
                        "Unable to compute stats for column, may not be computed correctly"
                    )

                (column_type, external_type) = self._manager.get_field_type(
                    column
                )
                # Boolean columns render from stats; unknown and geometry
                # columns get no chart.
                if column_type in ("boolean", "unknown", "geometry"):
                    cols_to_drop.append(column)

                # Handle columns with all nulls first
                # These get empty bins regardless of type
                if statistic and statistic.nulls == total_rows:
                    try:
                        bin_values[column] = []
                        cols_to_drop.append(column)
                        continue
                    except BaseException as e:
                        LOGGER.warning(
                            "Failed to drop all-null column %s: %s", column, e
                        )
                        continue

                # For now, we only compute value counts for categorical columns and small tables
                external_type = external_type.lower()
                categorical_type = (
                    "cat" in external_type or "enum" in external_type
                )
                if column_type == "string" and categorical_type:
                    try:
                        val_counts = self._get_value_counts(
                            column, DEFAULT_VALUE_COUNTS_SIZE, total_rows
                        )
                        if len(val_counts) > 0:
                            value_counts[column] = val_counts
                            cols_to_drop.append(column)
                        continue
                    except BaseException as e:
                        LOGGER.warning(
                            "Failed to get value counts for column %s: %s",
                            column,
                            e,
                        )

                # Bin values are only supported for numeric and temporal columns
                if column_type not in [
                    "integer",
                    "number",
                    "date",
                    "datetime",
                    "time",
                ]:
                    continue

                try:
                    bins = data.get_bin_values(column, DEFAULT_BIN_SIZE)
                    bin_values[column] = bins
                    if len(bins) > 0:
                        cols_to_drop.append(column)
                    continue
                except BaseException as e:
                    bin_aggregation_failed = True
                    # Duration/timedelta bins are unsupported by the charting
                    # path, so this expected failure does not emit a warning.
                    is_duration = external_type.startswith(
                        ("duration", "timedelta", "interval")
                    )
                    log = LOGGER.debug if is_duration else LOGGER.warning
                    log(
                        "Failed to get bin values for column %s: %s",
                        column,
                        e,
                    )

        should_fallback = show_charts and bin_aggregation_failed
        if should_fallback:
            LOGGER.debug("Bin aggregation failed, falling back to chart data")
            data = data.drop_columns(cols_to_drop)
            chart_data, _ = self._to_chart_data_url(data)

        return ColumnSummaries(
            data=chart_data,
            stats=stats,
            bin_values=bin_values,
            value_counts=value_counts,
            show_charts=show_charts,
            is_disabled=False,
        )

    def _get_value_counts(
        self, column: ColumnName, size: int, total_rows: int
    ) -> list[ValueCount]:
        """Get value counts for a column. The last item will be 'others' with the count of remaining
        unique values. If there are only unique values, we return 'unique values' instead.

        Args:
            column (ColumnName): The column to get value counts for.
            size (int): The number of value counts to return.
            total_rows (int): The total number of rows in the table.

        Returns:
            list[ValueCount]: The value counts.
        """
        if size <= 0 or total_rows <= 0:
            LOGGER.warning("Total rows and size is not valid")
            return []

        top_k_rows = self._searched_manager.calculate_top_k_rows(column, size)
        if len(top_k_rows) == 0:
            return []

        all_unique = top_k_rows[0][1] == 1
        if all_unique:
            return [ValueCount(value="unique values", count=total_rows)]

        value_counts = []

        if len(top_k_rows) == size:
            # reserve 1 for others
            top_k_rows = top_k_rows[:-1]

        sum_count = 0
        for value, count in top_k_rows:
            sum_count += count
            value = str(value) if value is not None else "null"
            value_counts.append(ValueCount(value=value, count=count))

        remaining = total_rows - sum_count
        if remaining > 0:
            unique_count = ValueCount(value="others", count=remaining)
            if len(value_counts) == size:
                value_counts[-1] = unique_count
            else:
                value_counts.append(unique_count)

        return value_counts

    @classmethod
    def _to_chart_data_url(
        cls, table_manager: TableManager[Any]
    ) -> tuple[str, Literal["csv", "json", "arrow"]]:
        """
        Get the data for the column summaries.

        Arrow is preferred (less memory and faster)
        fallback to CSV (more compact than JSON)

        We return a URL instead of the data directly
        so the browser can cache requests
        """
        if DependencyManager.pyarrow.has():
            try:
                data_url = mo_data.arrow(table_manager.to_arrow_ipc()).url
                return data_url, "arrow"
            except NotImplementedError:
                LOGGER.debug(
                    "Arrow export not implemented, falling back to CSV."
                )
            except Exception as e:
                LOGGER.error("Unexpected error exporting Arrow: %s", e)

        # Try CSV
        try:
            data_url = mo_data.csv(table_manager.to_csv({})).url
            return data_url, "csv"
        except (ValueError, NotImplementedError):
            LOGGER.debug("CSV export failed, falling back to JSON.")
        except BaseException as error:
            if isinstance(
                error,
                (KeyboardInterrupt, SystemExit, GeneratorExit, CancelledError),
            ):
                raise
            LOGGER.exception("Unexpected error exporting CSV")

        # Fallback to JSON
        try:
            data_url = mo_data.json(
                table_manager.to_json({}, ensure_ascii=True)
            ).url
            return data_url, "json"
        except Exception as e:
            LOGGER.error(
                "Failed to export table data as Arrow, CSV, or JSON: %s", e
            )
            raise

    def _get_data_url(self, args: EmptyArgs) -> GetDataUrlResponse:
        """Get the data URL for the entire table. Used for charting."""
        del args

        # Expose a non-trivial row index (e.g. a named datetime index) as a
        # column so it can be selected as a chart axis. Scoped to the chart
        # data path; downloads and the displayed table are unaffected.
        chart_manager = self._searched_manager.with_index_as_columns()

        if DependencyManager.altair.has():
            result = _to_marimo_arrow(chart_manager.data)
            return GetDataUrlResponse(
                data_url=result["url"],
                format=result["format"]["type"],
            )

        url, data_format = self._to_chart_data_url(chart_manager)
        return GetDataUrlResponse(
            data_url=url,
            format=data_format,
        )

    @functools.lru_cache(maxsize=1)  # noqa: B019
    def _apply_filters_query_sort_cached(
        self,
        filters: FilterGroup | None,
        query: str | None,
        sort: tuple[SortArgs, ...] | None,
    ) -> TableManager[Any]:
        """Cached version that expects hashable arguments."""
        return self._apply_filters_query_sort(
            filters,
            query,
            list(sort) if sort else None,
        )

    def _apply_filters_query_sort(
        self,
        filters: FilterGroup | None,
        query: str | None,
        sort: list[SortArgs] | None,
    ) -> TableManager[Any]:
        result = self._manager

        if filters and filters.children:
            column_dtypes = {
                name: dtype for name, (dtype, _) in result.get_field_types()
            }
            valid_group = _filter_valid_columns(filters, column_dtypes)

            if valid_group.children:
                data = apply_transforms_to_df(
                    result.data,
                    FilterRowsTransform(
                        type=TransformType.FILTER_ROWS,
                        where=valid_group,
                        operation="keep_rows",
                    ),
                )
                result = get_table_manager(data)

        if query:
            result = result.search(query)

        if sort:
            existing_columns = set(result.get_column_names())
            field_types = dict(result.get_field_types())
            valid_sort: list[SortArgs] = []
            for sort_arg in sort:
                if sort_arg.by not in existing_columns:
                    continue
                field_type = field_types.get(sort_arg.by)
                if field_type is not None and field_type[0] == "geometry":
                    LOGGER.warning(
                        "Ignoring sort on geometry column '%s'", sort_arg.by
                    )
                    continue
                valid_sort.append(sort_arg)
            if valid_sort:
                result = result.sort_values(valid_sort)

        return result

    def _calculate_top_k_rows(
        self, args: CalculateTopKRowsArgs
    ) -> CalculateTopKRowsResponse:
        """Calculate the top k values for a column, with counts.

        If the active filter set targets this column, those conditions are
        stripped before computing top-K so the picker can surface values the
        user's current filter would otherwise hide. Filters on other columns
        and the search query still apply.
        """
        column, k = args.column, args.k
        try:
            manager = self._searched_manager
            current_filters = self._current_filters
            if (
                current_filters is not None
                and current_filters.children
                and _filters_reference_column(current_filters, column)
            ):
                stripped = _strip_filters_for_column(current_filters, column)
                manager = self._apply_filters_query_sort(
                    stripped if stripped.children else None,
                    self._current_query,
                    None,
                )
            data = manager.calculate_top_k_rows(column, k)
            return CalculateTopKRowsResponse(data=data)
        # Some libs will panic like Polars, which are only caught with BaseException
        except BaseException as e:
            LOGGER.error("Failed to calculate top k rows: %s", e)
            return CalculateTopKRowsResponse(data=[])

    def _preview_column(self, args: PreviewColumnArgs) -> ColumnPreview:
        """Preview a column of a dataset."""
        column = args.column

        # We use a placeholder for table names
        column_preview = get_column_preview_dataset(
            self._searched_manager, "_df", column
        )
        return column_preview

    def _get_page_row_ids(
        self,
        skip: int,
        take: int,
        response: GetRowIdsResponse,
    ) -> list[int] | range:
        """Get the row IDs for a page of data.

        When all rows are present (no filter applied, e.g. sort-only),
        this reads actual `_marimo_row_id` values from the searched
        manager so that style/hover dict keys match what the frontend
        uses for lookup -- regardless of sort column or direction.

        For tables without stable row IDs (list/dict data), positional
        indices are returned since both the backend and frontend use
        positional indexing.
        """
        # If there was an error computing row IDs (e.g. lazy/unknown-row-count),
        # fall back to positional indexing without attempting to read from data.
        if response.error:
            return range(skip, skip + take)

        if response.all_rows:
            if self._has_stable_row_id:
                try:
                    # Slice to the requested page via take(), then read
                    # the index column. This avoids materializing the full
                    # index column and handles lazy backends (polars
                    # LazyFrame, duckdb, ibis) that do not support direct
                    # slice indexing on the data attribute.
                    page_manager = self._searched_manager.take(take, skip)
                    page_frame = getattr(page_manager, "as_frame", None)
                    if page_frame is not None:
                        page_data = page_frame()
                    else:
                        page_data = page_manager.data
                    return cast(
                        list[int],
                        page_data[INDEX_COLUMN_NAME].to_list(),
                    )
                except Exception:
                    LOGGER.warning(
                        "Failed to read %s from searched manager; "
                        "falling back to positional indices",
                        INDEX_COLUMN_NAME,
                    )
                    return range(skip, skip + take)
            return range(skip, skip + take)
        return response.row_ids[skip : skip + take]

    def _get_page_cell_values(
        self,
        skip: int,
        take: int,
        total_rows: int | Literal["too_many"],
    ) -> tuple[list[str], list[int] | range, dict[str, dict[str, Any]]]:
        """Get column names, row IDs, and a {row_id: {col: value}} lookup
        for the requested page. Takes the page slice once so callers
        avoid per-cell full-DataFrame scans."""
        columns = self._searched_manager.get_column_names()
        response = self._get_row_ids(EmptyArgs())

        if total_rows != "too_many" and skip + take > total_rows:
            take = total_rows - skip

        if take <= 0:
            return columns, [], {}

        row_ids: list[int] | range = self._get_page_row_ids(
            skip, take, response
        )

        page_manager = self._searched_manager.take(take, skip)

        if self._has_stable_row_id:
            cell_row_ids = [str(rid) for rid in row_ids]
        else:
            cell_row_ids = [str(i) for i in range(take)]

        all_cells = [
            TableCoordinate(row_id=rid, column_name=col)
            for rid in cell_row_ids
            for col in columns
        ]
        selected = page_manager.select_cells(all_cells)

        cell_to_orig: dict[str, str] = {
            cid: str(rid)
            for cid, rid in zip(cell_row_ids, row_ids, strict=False)
        }
        lookup: dict[str, dict[str, Any]] = {}
        for cell in selected:
            row_str = cell_to_orig.get(str(cell.row), str(cell.row))
            if row_str not in lookup:
                lookup[row_str] = {}
            lookup[row_str][cell.column] = cell.value

        return columns, row_ids, lookup

    def _style_cells(
        self,
        skip: int,
        take: int,
        total_rows: int | Literal["too_many"],
    ) -> CellStyles | None:
        """Calculate the styling of the cells in the table."""
        if self._style_cell is None:
            return None

        columns, row_ids, lookup = self._get_page_cell_values(
            skip, take, total_rows
        )

        result: CellStyles = {}
        for row in row_ids:
            row_str = str(row)
            row_values = lookup.get(row_str, {})
            row_styles: dict[str, dict[str, Any]] = {}
            for col in columns:
                try:
                    row_styles[col] = self._style_cell(
                        row_str, col, row_values.get(col)
                    )
                except BaseException as e:
                    LOGGER.warning(
                        "Failed to compute style for %s:%s: %s",
                        row_str,
                        col,
                        e,
                    )
                    row_styles[col] = {}
            result[row_str] = row_styles
        return result

    def _hover_cells(
        self,
        skip: int,
        take: int,
        total_rows: int | Literal["too_many"],
    ) -> dict[RowId, dict[ColumnName, str | None]] | None:
        """Calculate hover text for cells in the table (plain strings or None)."""
        if self._hover_cell is None:
            return None

        columns, row_ids, lookup = self._get_page_cell_values(
            skip, take, total_rows
        )

        result: dict[RowId, dict[ColumnName, str | None]] = {}
        for row in row_ids:
            row_str = str(row)
            row_values = lookup.get(row_str, {})
            row_hovers: dict[ColumnName, str | None] = {}
            for col in columns:
                try:
                    hover = self._hover_cell(row_str, col, row_values.get(col))
                    row_hovers[col] = str(hover) if hover is not None else None
                except BaseException as e:
                    LOGGER.warning(
                        "Failed to compute hover text for %s:%s: %s",
                        row_str,
                        col,
                        e,
                    )
                    row_hovers[col] = None
            result[row_str] = row_hovers
        return result

    def _clamp_columns(
        self, manager: TableManager[Any], max_columns: int | None
    ) -> TableManager[Any]:
        column_names = manager.get_column_names()
        if max_columns is None or len(column_names) <= max_columns:
            return manager

        columns_to_select = column_names[:max_columns]
        # Selection needs stable row IDs even when columns are clamped.
        if self._has_stable_row_id:
            columns_to_select = [INDEX_COLUMN_NAME] + columns_to_select
        return manager.select_columns(columns_to_select)

    def _prepare_page(
        self, manager: TableManager[Any], page_size: int
    ) -> _TablePage:
        if not self._lazy or not isinstance(manager, NarwhalsTableManager):
            return _TablePage(manager)

        frame = manager.as_frame()
        return _TablePage(
            manager=get_table_manager(frame.head(page_size).to_native()),
            has_next_page=frame.shape[0] > page_size,
        )

    def _search(self, args: SearchTableArgs) -> SearchTableResponse:
        """Search and filter the table data.

        Applies filters, search query, and sorting to the table data. Returns
        paginated results based on the specified page size and number.

        Args:
            args (SearchTableArgs): Search arguments containing:
                - page_size: Number of rows per page
                - page_number: Zero-based page index
                - query: Optional search query string
                - sort: Optional sorting configuration
                - filters: Optional list of filter conditions
                - limit: Optional row limit
                - max_columns: Optional max number of columns. None means show all columns,
                  MAX_COLUMNS_NOT_PROVIDED means use the table's max_columns setting.

        Returns:
            SearchTableResponse: Response containing:
                - data: Filtered and formatted table data for the requested page
                - total_rows: Total number of rows after applying filters
                - cell_styles: User defined styling information for each cell in the page
                - cell_hover_texts: User defined hover text for each cell in the page
        """
        if args.copy_cells is not None:
            return self._geometry_pages.copy(
                args.geometry_copy_token, args.copy_cells
            )

        offset = args.page_number * args.page_size
        max_columns = args.max_columns
        if max_columns == MAX_COLUMNS_NOT_PROVIDED:
            max_columns = self._max_columns

        if not args.query and not args.sort and not args.filters:
            result = self._manager
        else:
            filter_function = (
                self._apply_filters_query_sort_cached
                if is_hashable(args.filters, args.query, args.sort)
                else self._apply_filters_query_sort
            )
            result = filter_function(
                args.filters,
                args.query,
                tuple(args.sort) if args.sort else None,  # type: ignore
            )

        try:
            count = args.page_size + 1 if self._lazy else args.page_size
            data = self._clamp_columns(result.take(count, offset), max_columns)
            page = self._prepare_page(data, args.page_size)
            formatted_data, raw_data, token = serialize_table_page(
                page.manager, self._format_mapping, self._geometry_pages
            )
        except BaseException as e:
            # Translate native panics so they do not crash the kernel.
            raise TableSearchError(str(e)) from e

        total_rows: int | Literal["too_many"]
        if self._lazy:
            total_rows = "too_many"
        else:
            total_rows = result.get_num_rows(force=True) or 0

        self._current_filters = args.filters
        self._current_query = args.query
        self._searched_manager = result
        return SearchTableResponse(
            data=formatted_data,
            geometry_copy_token=token,
            total_rows=total_rows,
            cell_styles=self._style_cells(offset, args.page_size, total_rows),
            cell_hover_texts=self._hover_cells(
                offset, args.page_size, total_rows
            ),
            raw_data=raw_data,
            has_next_page=page.has_next_page,
        )

    def _get_row_ids(self, args: EmptyArgs) -> GetRowIdsResponse:
        """Get row IDs of a table. If searched, return searched rows else all_rows flag is True.

        Args:
            args (EmptyArgs): Empty arguments

        Returns:
            GetRowIdsResponse: Response containing:
                - row_ids: List of row IDs
                - all_rows: Whether all rows are selected
        """
        del args

        total_rows = self._manager.get_num_rows()
        num_rows_searched = self._searched_manager.get_num_rows()

        if total_rows is None or num_rows_searched is None:
            return GetRowIdsResponse(
                row_ids=[],
                all_rows=False,
                error="Failed to get row IDs: number of rows is unknown",
            )

        # If no search has been applied, return with all_rows=True to avoid passing row IDs
        if total_rows == num_rows_searched:
            return GetRowIdsResponse(row_ids=[], all_rows=True)

        if num_rows_searched > 1_000_000:
            return GetRowIdsResponse(
                row_ids=[],
                all_rows=False,
                error="Select all with search is not supported for large datasets. Please filter to less than 1,000,000 rows",
            )

        # For dictionary or list data, return sequential indices
        if isinstance(self.data, (dict, list)):
            return GetRowIdsResponse(
                row_ids=list(range(num_rows_searched)),
                all_rows=False,
            )

        # For dataframes
        try:
            row_ids = self._searched_manager.data[INDEX_COLUMN_NAME].to_list()
            return GetRowIdsResponse(row_ids=row_ids, all_rows=False)
        except Exception as e:
            return GetRowIdsResponse(
                row_ids=[],
                all_rows=False,
                error=f"Failed to get row IDs: {e!s}",
            )

    # Override _mime_ to return a plain HTML representation in non-interactive environments
    def _mime_(self) -> tuple[KnownMimeType, str]:
        if is_non_interactive():
            df = self.data
            # Generates a plain HTML representation of the table data,
            # useful for rendering in the GitHub viewer.
            repr_html = getcallable(df, "_repr_html_")
            if repr_html is not None:
                return ("text/html", cast(str, repr_html()))
            return ("text/html", str(df))
        return ("text/html", self.text)

    @functools.cached_property
    def default_page_size(self) -> int:
        return get_default_table_page_size()

    def __hash__(self) -> int:
        return id(self)


def _validate_frozen_columns(
    freeze_columns_left: Sequence[str] | None,
    freeze_columns_right: Sequence[str] | None,
    column_names_set: set[str],
    row_header_names_set: set[str],
) -> None:
    """Validate frozen column configurations.

    Validates that:
    1. The same column is not frozen on both sides
    2. All left-frozen columns exist as table columns or row-header names
    3. Right-frozen columns exist as table columns; row-header names are
       rejected with a friendly error since row headers always render on
       the left
    """

    freeze_columns_left_set = (
        set(freeze_columns_left) if freeze_columns_left else None
    )
    freeze_columns_right_set = (
        set(freeze_columns_right) if freeze_columns_right else None
    )

    if freeze_columns_left_set and freeze_columns_right_set:
        if not freeze_columns_left_set.isdisjoint(freeze_columns_right_set):
            raise ValueError("The same column cannot be frozen on both sides.")

    if freeze_columns_left_set:
        invalid = (
            freeze_columns_left_set - column_names_set - row_header_names_set
        )
        if invalid:
            raise ValueError(
                f"Column '{next(iter(invalid))}' not found in table."
            )

    if freeze_columns_right_set:
        row_header_on_right = freeze_columns_right_set & row_header_names_set
        if row_header_on_right:
            name = next(iter(row_header_on_right))
            raise ValueError(
                f"Row index '{name}' cannot be frozen on the right; "
                "row headers always render on the left. "
                "Use freeze_columns_left instead."
            )
        invalid = freeze_columns_right_set - column_names_set
        if invalid:
            raise ValueError(
                f"Column '{next(iter(invalid))}' not found in table."
            )


def _validate_column_visibility(
    hidden_columns: Sequence[str] | None,
    visible_columns: Sequence[str] | None,
    column_names_set: set[str],
    row_header_names_set: set[str],
) -> None:
    """Validate column visibility configurations.

    Validates that:
    1. Only one of visible_columns and hidden_columns is specified
    2. All specified columns exist in the table
    3. Row header columns (indexes) cannot be hidden
    """
    if visible_columns is not None and hidden_columns is not None:
        raise ValueError(
            "hidden_columns and visible_columns are mutually exclusive."
        )

    visible_columns_set = set(visible_columns) if visible_columns else None
    hidden_columns_set = set(hidden_columns) if hidden_columns else None

    for columns_set in [visible_columns_set, hidden_columns_set]:
        if not columns_set:
            continue

        row_header_overlap = columns_set & row_header_names_set
        if row_header_overlap:
            name = next(iter(row_header_overlap))
            raise ValueError(
                f"Cannot control visibility for row index '{name}'; "
                "Row indices are always visible."
            )

        invalid_columns = columns_set - column_names_set
        if invalid_columns:
            raise ValueError(
                f"Column '{next(iter(invalid_columns))}' not found in table."
            )


def _validate_column_formatting(
    text_justify_columns: dict[str, Literal["left", "center", "right"]] | None,
    wrapped_columns: list[str] | None,
    column_names_set: set[str],
) -> None:
    """Validate text justification and wrapped column configurations.

    Validates that:
    1. All columns specified in text_justify_columns exist in the table
    2. All justification values are valid ('left', 'center', 'right')
    3. All columns specified in wrapped_columns exist in the table
    """
    if text_justify_columns:
        valid_justifications = {"left", "center", "right"}
        for column, justify in text_justify_columns.items():
            if column not in column_names_set:
                raise ValueError(f"Column '{column}' not found in table.")
            if justify not in valid_justifications:
                raise ValueError(
                    f"Invalid justification '{justify}' for column '{column}'. "
                    f"Must be one of: {', '.join(valid_justifications)}."
                )

    if wrapped_columns:
        wrapped_columns_set = set(wrapped_columns)
        invalid = wrapped_columns_set - column_names_set
        if invalid:
            raise ValueError(
                f"Column '{next(iter(invalid))}' not found in table."
            )


def _validate_column_widths(
    column_widths: dict[str, int] | None,
    column_names_set: set[str],
) -> None:
    """Validate column width mapping.

    Ensures all specified columns exist in the table and widths are positive integers.
    """
    if not column_widths:
        return

    for column, width in column_widths.items():
        if column not in column_names_set:
            raise ValueError(f"Column '{column}' not found in table.")
        if not isinstance(width, int) or isinstance(width, bool) or width <= 0:
            raise ValueError(
                f"Width for column '{column}' must be a positive integer, got {width}."
            )


def _validate_header_tooltip(
    header_tooltip: dict[str, str] | None,
    column_names_set: set[str],
) -> None:
    """Validate header tooltip mapping.

    Ensures all specified columns exist in the table.
    """
    if header_tooltip:
        invalid = set(header_tooltip.keys()) - column_names_set
        if invalid:
            raise ValueError(
                f"Column '{next(iter(invalid))}' not found in table."
            )
