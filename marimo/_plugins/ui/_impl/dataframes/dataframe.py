# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    Any,
    Final,
    Literal,
    cast,
)

from marimo._messaging.mimetypes import KnownMimeType
from marimo._output.hypertext import is_non_interactive
from marimo._output.rich_help import mddoc
from marimo._plugins.ui._core.ui_element import UIElement
from marimo._plugins.ui._impl.dataframes.transforms.apply import (
    TransformsContainer,
    get_handler_for_dataframe,
)
from marimo._plugins.ui._impl.dataframes.transforms.types import (
    DataFrameType,
    Transformations,
    normalize_transforms_payload,
)
from marimo._plugins.ui._impl.table import (
    DownloadAsArgs,
    DownloadAsOptions,
    DownloadAsResponse,
    DownloadGeoJSONArgs,
    GeometryPageCache,
    GetSizeBytesResponse,
    SearchTableArgs,
    SearchTableResponse,
    SortArgs,
    TableSearchError,
    serialize_table_page,
)
from marimo._plugins.ui._impl.tables.format import FormatMapping
from marimo._plugins.ui._impl.tables.geometry_export import (
    ExportMetadata,
    GeometryExportError,
    get_export_metadata,
    has_geometry_columns,
)
from marimo._plugins.ui._impl.tables.table_manager import (
    FieldTypes,
    TableManager,
)
from marimo._plugins.ui._impl.tables.utils import (
    get_table_manager,
)
from marimo._plugins.ui._impl.utils.dataframe import (
    DelimitedOptions,
    DownloadOptions,
    JsonOptions,
    download_as,
    get_bound_name,
)
from marimo._plugins.validators import (
    validate_no_integer_columns,
    validate_page_size,
)
from marimo._runtime.functions import EmptyArgs, Function
from marimo._utils.memoize import memoize_last_value
from marimo._utils.methods import getcallable
from marimo._utils.narwhals_utils import is_narwhals_lazyframe, make_lazy
from marimo._utils.parse_dataclass import parse_raw
from marimo._utils.variable_name import infer_variable_name

if TYPE_CHECKING:
    from collections.abc import Callable

TOO_MANY_ROWS = 100_000


@dataclass
class GetDataFrameResponse:
    url: str
    total_rows: int | Literal["too_many"]
    # Columns that are actually row headers
    # This really only applies to Pandas, that has special index columns
    row_headers: FieldTypes
    field_types: FieldTypes
    # Column types at each transform step (index 0 = original, index N = after N transforms)
    column_types_per_step: list[FieldTypes]
    raw_data: str | None = None
    geometry_copy_token: str | None = None
    python_code: str | None = None
    sql_code: str | None = None


@dataclass
class GetColumnValuesArgs:
    column: str


@dataclass
class GetColumnValuesResponse:
    values: list[str | int | float | None]
    too_many_values: bool


class ColumnNotFound(Exception):
    def __init__(self, column: str):
        self.column = column
        super().__init__(f"Column {column} does not exist")


class GetDataFrameError(Exception):
    def __init__(self, error: str):
        self.error = error
        super().__init__(error)


@mddoc
class dataframe(UIElement[dict[str, Any], DataFrameType]):
    """Run transformations on a DataFrame or series.

    Supports any dataframe (e.g., Polars, Pandas, PyArrow, Ibis, DuckDB).

    Examples:
        ```python
        dataframe = mo.ui.dataframe(data)
        ```

    Attributes:
        value (DataFrameType): The transformed DataFrame or series.

    Args:
        df (DataFrameType): The DataFrame or series to transform.
        page_size (Optional[int], optional): The number of rows to show in the table.
            Defaults to 5.
        limit (Optional[int], optional): The number of items to load into memory, in case
            the data is remote and lazily fetched. This is likely true for SQL-backed
            dataframes via Ibis.
        show_download (bool, optional): Whether to show the download button.
            Defaults to True.
        format_mapping (Optional[Dict[str, Union[str, Callable[..., Any]]]], optional): A mapping from
            column names to formatting strings or functions.
        download_csv_encoding (str | None, optional): Encoding used when downloading CSV.
            Defaults to the runtime config value (or "utf-8" if not configured).
            Set to "utf-8-sig" to include BOM for Excel.
        download_csv_separator (str | None, optional): Separator used in CSV downloads.
            Defaults to ",".
        download_json_ensure_ascii (bool, optional): Whether to escape non-ASCII characters
            in JSON downloads. Defaults to True.
        on_change (Optional[Callable[[DataFrameType], None]], optional): Optional callback
            to run when this element's value changes.
        lazy (Optional[bool], optional): When lazy is True, an 'Apply' button will be shown to apply transformations.
            Defaults to None where lazy is inferred from the dataframe and row count.
    """

    _name: Final[str] = "marimo-dataframe"

    def __init__(
        self,
        df: DataFrameType,
        on_change: Callable[[DataFrameType], None] | None = None,
        page_size: int | None = 5,
        limit: int | None = None,
        show_download: bool = True,
        *,
        format_mapping: FormatMapping | None = None,
        download_csv_encoding: str | None = None,
        download_csv_separator: str | None = None,
        download_json_ensure_ascii: bool = True,
        lazy: bool | None = None,
    ) -> None:
        validate_no_integer_columns(df)
        # This will raise an error if the dataframe type is not supported.
        handler = get_handler_for_dataframe(df)

        dataframe_name = infer_variable_name(df, "df")

        # Make the dataframe lazy and keep an undo callback to restore original type
        nw_df, self._undo = make_lazy(df)

        self._limit = limit
        self._dataframe_name = dataframe_name
        self._data = df
        self._download_csv_encoding = download_csv_encoding
        self._download_csv_separator = download_csv_separator
        self._download_json_ensure_ascii = download_json_ensure_ascii
        self._handler = handler
        self._manager = self._get_cached_table_manager(df, self._limit)
        self._format_mapping = format_mapping
        self._geometry_pages = GeometryPageCache()
        self._transform_container = TransformsContainer(nw_df, handler)
        self._error: str | None = None
        self._page_size = page_size or 5  # Default to 5 rows (.head())
        self._show_download = show_download
        rows = self._manager.get_num_rows(force=False)
        if lazy is None:
            lazy = is_narwhals_lazyframe(df) or (
                rows is None or rows > TOO_MANY_ROWS
            )
        self._lazy = lazy
        validate_page_size(self._page_size)

        super().__init__(
            component_name=dataframe._name,
            initial_value={
                "transforms": [],
            },
            on_change=on_change,
            label="",
            args={
                "columns": self._get_column_types(),
                "dataframe-name": dataframe_name,
                "total": rows,
                "page-size": page_size,
                "show-download": show_download,
                "download-csv-encoding": download_csv_encoding,
                "download-csv-separator": download_csv_separator,
                "download-json-ensure-ascii": download_json_ensure_ascii,
                "lazy": self._lazy,
            },
            functions=(
                Function(
                    name="get_dataframe",
                    arg_cls=EmptyArgs,
                    function=self._get_dataframe,
                ),
                Function(
                    name="get_column_values",
                    arg_cls=GetColumnValuesArgs,
                    function=self._get_column_values,
                ),
                Function(
                    name="search",
                    arg_cls=SearchTableArgs,
                    function=self._search,
                ),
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
                    name="get_size_bytes",
                    arg_cls=EmptyArgs,
                    function=self._get_size_bytes,
                ),
            ),
        )

    # Override _mime_ to return a plain HTML representation in non-interactive environments
    def _mime_(self) -> tuple[KnownMimeType, str]:
        if is_non_interactive():
            # Generates a plain HTML representation of the table data,
            # useful for rendering in the GitHub viewer.
            repr_html = getcallable(self._data, "_repr_html_")
            if repr_html is not None:
                return ("text/html", cast(str, repr_html()))
            return ("text/html", str(self._data))
        return ("text/html", self.text)

    def _get_column_types(self) -> list[list[str | int]]:
        return [
            [name, dtype[0], dtype[1]]
            for name, dtype in self._manager.get_field_types()
        ]

    def _get_dataframe(self, _args: EmptyArgs) -> GetDataFrameResponse:
        if self._error is not None:
            raise GetDataFrameError(self._error)

        manager = self._get_cached_table_manager(self._value, self._limit)
        response = self._search(
            SearchTableArgs(page_size=self._page_size, page_number=0)
        )
        self._geometry_pages.initial_token = response.geometry_copy_token
        container = self._transform_container
        return GetDataFrameResponse(
            url=str(response.data),
            raw_data=response.raw_data,
            geometry_copy_token=response.geometry_copy_token,
            total_rows=response.total_rows,
            row_headers=manager.get_row_headers(),
            field_types=manager.get_field_types(),
            column_types_per_step=container.column_types_per_step,
            python_code=self._handler.as_python_code(
                container.original_df,
                self._dataframe_name,
                self._manager.get_column_names(),
                container.transforms_for_code,
                filter_schemas=container.filter_schemas,
            ),
            sql_code=self._handler.as_sql_code(container.snapshot_df),
        )

    def _get_column_values(
        self, args: GetColumnValuesArgs
    ) -> GetColumnValuesResponse:
        """Get filter choices for a column."""
        LIMIT = 500

        columns = self._manager.get_column_names()
        if args.column not in columns:
            raise ColumnNotFound(args.column)

        # One extra value tells us whether the list is complete.
        unique_values = self._manager.get_unique_column_values(
            args.column, limit=LIMIT + 1
        )
        if len(unique_values) <= LIMIT:
            return GetColumnValuesResponse(
                values=sorted(unique_values, key=str),
                too_many_values=False,
            )
        else:
            return GetColumnValuesResponse(
                values=[],
                too_many_values=True,
            )

    def _convert_value(self, value: dict[str, Any] | None) -> DataFrameType:
        self._error = None
        if value is not None:
            try:
                transformations = parse_raw(
                    normalize_transforms_payload(value), Transformations
                )
                return self._undo(
                    self._transform_container.apply(transformations)
                )
            except Exception as e:
                self._error = f"Error applying dataframe transform: {e!s}\n\n"
                sys.stderr.write(self._error)
        return self._undo(self._transform_container.original_df)

    def _search(self, args: SearchTableArgs) -> SearchTableResponse:
        if args.copy_cells is not None:
            return self._geometry_pages.copy(
                args.geometry_copy_token, args.copy_cells
            )

        offset = args.page_number * args.page_size

        # Apply filters, query, and functools.sort using the cached method
        result = self._apply_filters_query_sort(args.query, args.sort)

        try:
            page = result.take(args.page_size, offset)
            data, raw_data, token = serialize_table_page(
                page, self._format_mapping, self._geometry_pages
            )
        except BaseException as e:
            # Catch and re-raise the error as a non-BaseException
            # to avoid crashing the kernel
            raise TableSearchError(str(e)) from e

        return SearchTableResponse(
            data=data,
            raw_data=raw_data,
            geometry_copy_token=token,
            total_rows=result.get_num_rows(force=True) or 0,
        )

    def _get_export_metadata(self, args: EmptyArgs) -> ExportMetadata:
        del args
        return get_export_metadata(get_table_manager(self._value))

    def _download_as(self, args: DownloadAsArgs) -> DownloadAsResponse:
        return self._download(args)

    def _download_geojson(
        self, args: DownloadGeoJSONArgs
    ) -> DownloadAsResponse:
        return self._download(args)

    def _download(
        self, args: DownloadAsArgs | DownloadGeoJSONArgs
    ) -> DownloadAsResponse:
        """Download the transformed dataframe in the specified format.

        Downloads the dataframe with all current transformations applied.

        Args:
            args (DownloadAsArgs | DownloadGeoJSONArgs): Arguments specifying
                the download format and optional export settings.

        Returns:
            DownloadAsResponse: URL and filename for the downloaded file.

        Raises:
            ValueError: If format is not supported.
        """
        df = self._value
        native_parquet = (
            isinstance(args, DownloadAsArgs) and args.native_parquet
        )
        if args.format in ("parquet", "geojson") and not native_parquet:
            full_manager = get_table_manager(df)
            manager = (
                full_manager
                if has_geometry_columns(full_manager)
                else self._get_cached_table_manager(df, self._limit)
            )
        else:
            manager = self._get_cached_table_manager(df, self._limit)

        bound_filename = get_bound_name(self._id)

        widget_defaults = DownloadOptions(
            delimited=DelimitedOptions(
                encoding=self._download_csv_encoding,
                separator=self._download_csv_separator,
            ),
            json=JsonOptions(ensure_ascii=self._download_json_ensure_ascii),
        )
        options = (args.options or DownloadAsOptions()).resolve(
            widget_defaults
        )

        try:
            url, filename = download_as(
                manager,
                args.format,
                options=options,
                filename=bound_filename,
                geometry_column=args.geometry_column,
                native_parquet=native_parquet,
            )
        except GeometryExportError as e:
            return DownloadAsResponse(
                error=str(e),
                code=e.code,
                column=e.column,
                missing_packages=e.missing_packages,
            )
        return DownloadAsResponse(url=url, filename=filename)

    def _apply_filters_query_sort(
        self,
        query: str | None,
        sort: list[SortArgs] | None,
    ) -> TableManager[DataFrameType]:
        result = self._get_cached_table_manager(self._value, self._limit)

        if query:
            result = result.search(query)

        if sort:
            existing_columns = set(result.get_column_names())
            valid_sort = [s for s in sort if s.by in existing_columns]
            if valid_sort:
                result = result.sort_values(valid_sort)

        return result

    @memoize_last_value
    def _get_cached_table_manager(
        self, value: DataFrameType, limit: int | None
    ) -> TableManager[DataFrameType]:
        tm = get_table_manager(value)
        if limit is not None:
            tm = tm.take(limit, 0)
        return tm

    def _get_size_bytes(self, args: EmptyArgs) -> GetSizeBytesResponse:
        del args
        manager = self._get_cached_table_manager(self._value, self._limit)
        return GetSizeBytesResponse(size_bytes=manager.estimate_size_bytes())
