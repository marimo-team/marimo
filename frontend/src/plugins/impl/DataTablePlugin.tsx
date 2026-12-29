/* Copyright 2026 Marimo. All rights reserved. */

import {
  Table as TableContract,
  type TableConfig,
  type TableState,
  TableViewArgs,
} from "@marimo-team/client/widgets/table";
import { Provider as SlotzProvider } from "@marimo-team/react-slotz";

import type {
  ColumnFiltersState,
  OnChangeFn,
  PaginationState,
  RowSelectionState,
  SortingState,
  Table as TanstackTable,
} from "@tanstack/react-table";
import { Provider, useAtomValue } from "jotai";
import { Table2Icon } from "lucide-react";
import type { JSX } from "react";
import React, {
  memo,
  useCallback,
  useEffect,
  useId,
  useMemo,
  useState,
} from "react";
import { useLocale } from "react-aria";
import useEvent from "react-use-event-hook";
import { z } from "zod";
import type { CellSelectionState } from "@/components/data-table/cell-selection/types";
import type { CellStyleState } from "@/components/data-table/cell-styling/types";
import { TablePanel } from "@/components/data-table/charts/charts";
import { hasChart } from "@/components/data-table/charts/storage";
import { ColumnChartSpecModel } from "@/components/data-table/column-summary/chart-spec-model";
import { ColumnChartContext } from "@/components/data-table/column-summary/column-summary";
import { downloadSizeLimitAtom } from "@/components/data-table/download-policy/atoms";
import { filtersToFilterGroup } from "@/components/data-table/filters";
import { usePanelOwnership } from "@/components/data-table/hooks/use-panel-ownership";
import { LoadingTable } from "@/components/data-table/loading-table";
import {
  type DownloadAsArgs,
  type DownloadAsFunction,
  DownloadAsSchema,
  type DownloadGeoJSON,
  DownloadGeoJSONSchema,
  type GetExportMetadata,
  GetExportMetadataSchema,
} from "@/components/data-table/schemas";
import { TableExplorerPanel } from "@/components/data-table/table-explorer-panel/table-explorer-panel";
import {
  type BinValues,
  type ColumnHeaderStats,
  type ColumnName,
  type DataTableSelection,
  type FieldTypesWithExternalType,
  INDEX_COLUMN_NAME,
  TOO_MANY_ROWS,
  type TooManyRows,
  toFieldTypes,
  type ValueCounts,
} from "@/components/data-table/types";
import {
  getPageIndexForRow,
  loadTableAndRawData,
  loadTableData,
} from "@/components/data-table/utils";
import { ErrorBoundary } from "@/components/editor/boundary/ErrorBoundary";
import { ContextAwarePanelItem } from "@/components/editor/chrome/panels/context-aware-panel/context-aware-panel";
import { Alert, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { DelayMount } from "@/components/utils/delay-mount";
import { type CellId, findCellId, UIElementId } from "@/core/cells/ids";
import {
  OBJECT_ID_ATTR,
  RANDOM_ID_ATTR,
} from "@/core/dom/ui-element-constants";
import { slotsController } from "@/core/slots/slots";
import { store } from "@/core/state/jotai";
import { hasTrustedNotebookContext } from "@/core/static/export-context";
import { isStaticNotebook } from "@/core/static/static-state";
import { isIslands } from "@/core/islands/utils";
import { isInVscodeExtension } from "@/core/vscode/is-in-vscode";
import { useAsyncData } from "@/hooks/useAsyncData";
import { useDeepCompareMemoize } from "@/hooks/useDeepCompareMemoize";
import { useEffectSkipFirstRender } from "@/hooks/useEffectSkipFirstRender";
import { Arrays } from "@/utils/arrays";
import { Functions } from "@/utils/functions";
import { Logger } from "@/utils/Logger";
import { prettyNumber } from "@/utils/numbers";
import {
  generateColumns,
  inferFieldTypes,
} from "../../components/data-table/columns";
import { DataTable } from "../../components/data-table/data-table";
import { createPlugin } from "../core/builder";
import { useOutputCell } from "../core/output-cell";
import { rpc } from "../core/rpc";
import { getWidgetModelId, WidgetModel } from "../core/WidgetModel";
import { Banner } from "./common/error-banner";
import { Labeled } from "./common/labeled";
import {
  FilterGroupSchema,
  type FilterGroupType,
  columnToFieldTypesSchema,
} from "./data-frames/schema";

type CsvURL = string;
export type TableData<T> = T[] | CsvURL;

interface ColumnSummaries<T = unknown> {
  data: TableData<T> | null | undefined;
  stats: Record<ColumnName, ColumnHeaderStats>;
  bin_values: Record<ColumnName, BinValues>;
  value_counts: Record<ColumnName, ValueCounts>;
  show_charts: boolean;
  is_disabled?: boolean;
}

export type GetRowIds = (opts: TableViewArgs) => Promise<{
  row_ids: number[];
  all_rows: boolean;
  error: string | null;
}>;

export type GetDataUrl = (opts: {}) => Promise<{
  data_url: string | object[];
  format: "csv" | "json" | "arrow";
}>;

export type CalculateTopKRows = (req: {
  column: string;
  k: number;
}) => Promise<{
  data: [unknown, number][];
}>;

export type PreviewColumn = (opts: { column: string }) => Promise<{
  chart_spec: string | null;
  chart_code: string | null;
  error: string | null;
  missing_packages: string[] | null;
  stats: ColumnHeaderStats | null;
}>;

export interface GetRowResult {
  rows: unknown[];
}

function withRowIds<T>(rows: T[], ids: number[] | null | undefined): T[] {
  return ids
    ? rows.map((row, i) =>
        Object.defineProperty({ ...row }, INDEX_COLUMN_NAME, { value: ids[i] }),
      )
    : rows;
}

const maybeNumber = z.union([z.number(), z.nan(), z.string()]).nullable();
const columnStats = z.object({
  total: z.number().nullable(),
  nulls: z.number().nullable(),
  unique: z.number().nullable(),
  true: z.number().nullable(),
  false: z.number().nullable(),
  min: maybeNumber,
  max: maybeNumber,
  std: maybeNumber,
  mean: maybeNumber,
  median: maybeNumber,
  p5: maybeNumber,
  p25: maybeNumber,
  p75: maybeNumber,
  p95: maybeNumber,
});

const binValues: z.ZodType<BinValues> = z.array(
  z.object({
    bin_start: z.union([z.number(), z.string(), z.instanceof(Date)]),
    bin_end: z.union([z.number(), z.string(), z.instanceof(Date)]),
    count: z.number(),
  }),
);

const valueCounts: z.ZodType<ValueCounts> = z.array(
  z.object({
    value: z.string(),
    count: z.number(),
  }),
);

/**
 * Arguments for a data table
 *
 * @param label - a label of the table
 * @param data - the data to display, or a URL to load the data from
 */
interface Data<T> {
  label: string | null;
  data: TableData<T>;
  rawData?: TableData<T> | null;
  totalRows: number | TooManyRows;
  pagination: boolean;
  pageSize: number;
  maxHeight?: number;
  selection: DataTableSelection;
  showDownload: boolean;
  showSearch: boolean;
  showFilters: boolean;
  showColumnSummaries: boolean | "stats" | "chart";
  showDataTypes: boolean;
  showPageSizeSelector: boolean;
  showColumnExplorer: boolean;
  showRowExplorer: boolean;
  showChartBuilder: boolean;
  rowHeaders: FieldTypesWithExternalType;
  fieldTypes?: FieldTypesWithExternalType | null;
  freezeColumnsLeft?: string[];
  freezeColumnsRight?: string[];
  hiddenColumns?: string[];
  textJustifyColumns?: Record<string, "left" | "center" | "right">;
  wrappedColumns?: string[];
  columnWidths?: Record<string, number>;
  headerTooltip?: Record<string, string>;
  totalColumns: number;
  maxColumns: number | "all";
  hasStableRowId: boolean;
  lazy: boolean;
  cellHoverTexts?: Record<string, Record<string, string | null>> | null;
}

// oxlint-disable-next-line typescript/consistent-type-definitions
type DataTableFunctions<Filters = FilterGroupType> = {
  download_as: DownloadAsFunction;
  download_geojson: DownloadGeoJSON;
  get_export_metadata: GetExportMetadata;
  get_column_summaries: <T>(opts: {}) => Promise<ColumnSummaries<T>>;
  search: <T>(req: {
    sort?: {
      by: string;
      descending: boolean;
    }[];
    query?: string;
    filters?: Filters;
    page_number: number;
    page_size: number;
    max_columns?: number | null;
  }) => Promise<{
    data: TableData<T>;
    total_rows: number | TooManyRows;
    has_next_page?: boolean | null;
    cell_styles?: CellStyleState | null;
    cell_hover_texts?: Record<string, Record<string, string | null>> | null;
    raw_data?: TableData<T> | null;
    row_ids?: number[] | null;
  }>;
  get_data_url?: GetDataUrl;
  get_row_ids?: GetRowIds;
  calculate_top_k_rows?: CalculateTopKRows;
  preview_column?: PreviewColumn;
  get_size_bytes: (opts: TableViewArgs) => Promise<{
    size_bytes?: number | null;
  }>;
};

type S = TableState["value"];

const cellHoverTextSchema = z
  .record(z.string(), z.record(z.string(), z.string().nullable()))
  .optional();

const viewArgs = z.object({
  search: TableViewArgs.shape.search.removeDefault().optional(),
});
const looseViewArgs = viewArgs.loose();

function tableProps(config: TableConfig) {
  return {
    label: config.label,
    data: config.data,
    rawData: config["raw-data"],
    totalRows: config["total-rows"],
    totalColumns: config["total-columns"],
    maxColumns: config["max-columns"],
    pagination: config.pagination,
    pageSize: config["page-size"],
    fieldTypes: config["field-types"],
    showFilters: config["show-filters"],
    showDownload: config["show-download"],
    showSearch: config["show-search"],
    showColumnSummaries: config["show-column-summaries"],
    showDataTypes: config["show-data-types"],
    showPageSizeSelector: config["show-page-size-selector"],
    showColumnExplorer: config["show-column-explorer"],
    showChartBuilder: config["show-chart-builder"],
    rowHeaders: config["row-headers"],
    freezeColumnsLeft: config["freeze-columns-left"],
    freezeColumnsRight: config["freeze-columns-right"],
    hiddenColumns: config["hidden-columns"],
    textJustifyColumns: config["text-justify-columns"],
    wrappedColumns: config["wrapped-columns"],
    columnWidths: config["column-widths"],
    headerTooltip: config["header-tooltip"],
    hasStableRowId: config["has-stable-row-id"],
    cellStyles: config["cell-styles"],
    hoverTemplate: config["hover-template"],
    cellHoverTexts: config["cell-hover-texts"],
    maxHeight: config["max-height"],
    showRowExplorer: true,
    lazy: config.lazy,
    preload: config.preload,
  };
}

export const DataTablePlugin = createPlugin<S>("marimo-table")
  .withData(
    z.object({
      initialValue: z.union([
        z.array(z.number()),
        z.array(z.object({ rowId: z.string(), columnName: z.string() })),
      ]),
      label: z.string().nullable(),
      data: z.union([z.string(), z.array(z.looseObject({}))]),
      rawData: z.union([z.string(), z.array(z.looseObject({}))]).nullish(),
      totalRows: z.union([z.number(), z.literal(TOO_MANY_ROWS)]),
      pagination: z.boolean().default(false),
      pageSize: z.number().default(10),
      selection: z
        .enum(["single", "multi", "single-cell", "multi-cell"])
        .nullable()
        .default(null),
      showDownload: z.boolean().default(false),
      showFilters: z.boolean().default(false),
      showColumnSummaries: z
        .union([z.boolean(), z.enum(["stats", "chart"])])
        .default(true),
      showDataTypes: z.boolean().default(true),
      showPageSizeSelector: z.boolean().default(true),
      showColumnExplorer: z.boolean().default(true),
      showRowExplorer: z.boolean().default(true),
      showChartBuilder: z.boolean().default(true),
      showSearch: z.boolean().default(true),
      rowHeaders: columnToFieldTypesSchema,
      freezeColumnsLeft: z.array(z.string()).optional(),
      freezeColumnsRight: z.array(z.string()).optional(),
      hiddenColumns: z.array(z.string()).optional(),
      textJustifyColumns: z
        .record(z.string(), z.enum(["left", "center", "right"]))
        .optional(),
      wrappedColumns: z.array(z.string()).optional(),
      columnWidths: z
        .record(z.string(), z.number().int().positive())
        .optional(),
      headerTooltip: z.record(z.string(), z.string()).optional(),
      fieldTypes: columnToFieldTypesSchema.nullish(),
      totalColumns: z.number(),
      maxColumns: z.union([z.number(), z.literal("all")]).default("all"),
      hasStableRowId: z.boolean().default(false),
      maxHeight: z.number().optional(),
      cellStyles: z
        .record(z.string(), z.record(z.string(), z.looseObject({})))
        .optional(),
      hoverTemplate: z.string().optional(),
      cellHoverTexts: cellHoverTextSchema,
      // Whether to load the data lazily.
      lazy: z.boolean().default(false),
      // If lazy, this will preload the first page of data
      // without user confirmation.
      preload: z.boolean().default(false),
    }),
  )
  .withFunctions<DataTableFunctions>({
    download_as: {
      ...DownloadAsSchema,
      input: DownloadAsSchema.input.and(viewArgs),
    },
    download_geojson: {
      ...DownloadGeoJSONSchema,
      input: DownloadGeoJSONSchema.input.and(viewArgs),
    },
    get_export_metadata: GetExportMetadataSchema,
    get_column_summaries: rpc.input(looseViewArgs).output(
      z.object({
        data: z.union([z.string(), z.array(z.looseObject({}))]).nullable(),
        stats: z.record(z.string(), columnStats),
        bin_values: z.record(z.string(), binValues),
        value_counts: z.record(z.string(), valueCounts),
        show_charts: z.boolean(),
        is_disabled: z.boolean().optional(),
      }),
    ),
    search: rpc
      .input(
        z.object({
          sort: z
            .array(
              z.object({
                by: z.string(),
                descending: z.boolean(),
              }),
            )
            .optional(),
          query: z.string().optional(),
          filters: FilterGroupSchema.optional(),
          page_number: z.number(),
          page_size: z.number(),
          max_columns: z.number().nullable().optional(),
        }),
      )
      .output(
        z.object({
          data: z.union([z.string(), z.array(z.looseObject({}))]),
          total_rows: z.union([z.number(), z.literal(TOO_MANY_ROWS)]),
          has_next_page: z.boolean().nullish(),
          cell_styles: z
            .record(z.string(), z.record(z.string(), z.looseObject({})))
            .nullable(),
          cell_hover_texts: cellHoverTextSchema.nullable(),
          raw_data: z.union([z.string(), z.array(z.looseObject({}))]).nullish(),
        }),
      ),
    get_row_ids: rpc.input(looseViewArgs).output(
      z.object({
        row_ids: z.array(z.number()),
        all_rows: z.boolean(),
        error: z.string().nullable(),
      }),
    ),
    get_data_url: rpc.input(looseViewArgs).output(
      z.object({
        data_url: z.union([z.string(), z.array(z.looseObject({}))]),
        format: z.enum(["csv", "json", "arrow"]),
      }),
    ),
    calculate_top_k_rows: rpc
      .input(viewArgs.extend({ column: z.string(), k: z.number() }))
      .output(
        z.object({
          data: z.array(z.tuple([z.any(), z.number()])),
        }),
      ),
    preview_column: rpc.input(viewArgs.extend({ column: z.string() })).output(
      z.object({
        chart_spec: z.string().nullable(),
        chart_code: z.string().nullable(),
        error: z.string().nullable(),
        missing_packages: z.array(z.string()).nullable(),
        stats: columnStats.nullable(),
      }),
    ),
    get_size_bytes: rpc
      .input(viewArgs)
      .output(z.object({ size_bytes: z.number().nullish() })),
  })
  .renderer((props) => {
    const id = getWidgetModelId(props.host);
    return (
      <TableProviders>
        {id ? (
          <WidgetModel
            key={id}
            contract={TableContract}
            id={id}
            plugin={props}
            fallback={
              <div inert={true}>
                <LoadingDataTableComponent
                  {...props.data}
                  {...props.functions}
                  host={props.host}
                  value={props.value}
                  setValue={props.setValue}
                  modelBacked={true}
                  lazy={false}
                  selection={null}
                  pagination={false}
                  showSearch={false}
                  showDownload={false}
                  showFilters={false}
                  showColumnSummaries={false}
                  showColumnExplorer={false}
                  showChartBuilder={false}
                  showRowExplorer={false}
                  showPageSizeSelector={false}
                />
              </div>
            }
          >
            {({ config, value, writable, setValue, rpcs }) => (
              <LazyDataTableComponent
                {...tableProps(config)}
                {...rpcs}
                host={props.host}
                value={value}
                selection={writable ? (config.selection ?? null) : null}
                setValue={setValue}
                modelBacked={true}
              />
            )}
          </WidgetModel>
        ) : (
          <LazyDataTableComponent
            {...props.data}
            {...props.functions}
            host={props.host}
            value={props.value}
            setValue={props.setValue}
          />
        )}
      </TableProviders>
    );
  });

/**
 * Tracks which lazy tables have been previewed across remounts (e.g. tab switches).
 * Keyed by uiElementId (stable across remounts) with randomId as value
 * (changes on cell re-execution, so stale entries are naturally invalidated).
 */
const previewedTables = new Map<UIElementId, string>();

function wasTablePreviewed(
  uiElementId: UIElementId | null | undefined,
  randomId: string | null | undefined,
): boolean {
  return (
    uiElementId != null &&
    randomId != null &&
    previewedTables.get(uiElementId) === randomId
  );
}

function markTablePreviewed(
  uiElementId: UIElementId | null | undefined,
  randomId: string | null | undefined,
): void {
  if (uiElementId != null && randomId != null) {
    previewedTables.set(uiElementId, randomId);
  }
}

const LazyDataTableComponent = ({
  preload,
  ...props
}: DataTableProps<Record<string, unknown>> & { preload: boolean }) => {
  const { host, lazy: initialIsLazy } = props;
  const parentElement = host.closest(`[${OBJECT_ID_ATTR}]`);
  const uiElementId = parentElement ? UIElementId.parse(parentElement) : null;

  const randomId = host
    .closest(`[${RANDOM_ID_ATTR}]`)
    ?.getAttribute(RANDOM_ID_ATTR);

  const [isLazy, setIsLazy] = useState(
    initialIsLazy && !preload && !wasTablePreviewed(uiElementId, randomId),
  );

  if (isLazy) {
    return (
      <div className="flex h-20 items-center justify-center">
        <Button
          variant="outline"
          size="xs"
          onClick={() => {
            markTablePreviewed(uiElementId, randomId);
            setIsLazy(false);
          }}
        >
          <Table2Icon className="mr-2 h-4 w-4" />
          Preview data
        </Button>
      </div>
    );
  }
  return <LoadingDataTableComponent {...props} />;
};

interface DataTableProps<T>
  extends Data<T>, DataTableFunctions<ReturnType<typeof filtersToFilterGroup>> {
  modelBacked?: boolean;
  className?: string;
  // Selection
  value: S;
  setValue: (value: S) => void;
  // Filters
  enableFilters?: boolean;
  cellStyles?: CellStyleState | null;
  hoverTemplate?: string | null;
  cellHoverTexts?: Record<string, Record<string, string | null>> | null;
  toggleDisplayHeader?: () => void;
  isChartBuilderOpen?: boolean;
  host: HTMLElement;
  cellId?: CellId | null;
}

export type SetFilters = OnChangeFn<ColumnFiltersState>;

interface DataTableSearchProps {
  // Pagination
  paginationState: PaginationState;
  setPaginationState: OnChangeFn<PaginationState>;
  // Sorting
  sorting: SortingState;
  setSorting: OnChangeFn<SortingState>;
  // Searching
  searchQuery: string | undefined;
  setSearchQuery: ((query: string) => void) | undefined;
  reloading: boolean;
  // Filters
  filters?: ColumnFiltersState;
  setFilters?: SetFilters;
  hasStableRowId: boolean;
  hasNextPage?: boolean;
}

export const LoadingDataTableComponent = memo(
  <T extends {}>(
    props: Omit<DataTableProps<T>, "sorting"> & { data: TableData<T> },
  ) => {
    const cellId = findCellId(props.host);
    const outputCell = useOutputCell();

    const search = props.search;
    const setValue = props.setValue;
    // Sorting/searching state
    const [sorting, setSorting] = useState<SortingState>([]);
    const [paginationState, setPaginationState] =
      React.useState<PaginationState>({
        pageSize: props.pageSize,
        pageIndex: 0,
      });
    const [searchQuery, setSearchQuery] = useState<string>("");
    const [filters, setFilters] = useState<ColumnFiltersState>([]);
    const [displayHeader, setDisplayHeader] = useState(() => {
      // Show the header if a single chart is configured
      if (!props.showChartBuilder || !cellId) {
        return false;
      }
      return hasChart(cellId);
    });

    // Only legacy tables without source IDs select by position in the page.
    useEffectSkipFirstRender(() => {
      if (!props.modelBacked && !props.hasStableRowId) {
        setValue([]);
      }
    }, [
      setValue,
      filters,
      searchQuery,
      sorting,
      props.hasStableRowId,
      props.modelBacked,
    ]);

    const [previousPageSize, setPreviousPageSize] = useState(props.pageSize);
    // Reconcile before requesting data for the updated table configuration.
    if (previousPageSize !== props.pageSize) {
      setPreviousPageSize(props.pageSize);
      setPaginationState({ pageIndex: 0, pageSize: props.pageSize });
    }

    const resetLazyPage = useEvent(() => {
      if (props.lazy) {
        setPaginationState((state) =>
          state.pageIndex === 0 ? state : { ...state, pageIndex: 0 },
        );
      }
    });

    const handleSortingChange: OnChangeFn<SortingState> = useEvent(
      (updater) => {
        setSorting(updater);
        resetLazyPage();
      },
    );
    const handleFiltersChange: SetFilters = useEvent((updater) => {
      setFilters(updater);
      resetLazyPage();
    });
    const handleSearchQueryChange = useEvent((query: string) => {
      setSearchQuery(query);
      resetLazyPage();
    });

    const searchArgs = useMemo(
      () => ({
        sort:
          sorting.length > 0
            ? sorting.map((s) => ({ by: s.id, descending: s.desc }))
            : undefined,
        query: searchQuery,
        page_number: paginationState.pageIndex,
        page_size: paginationState.pageSize,
        filters: filtersToFilterGroup(filters),
      }),
      [
        sorting,
        filters,
        searchQuery,
        paginationState.pageIndex,
        paginationState.pageSize,
      ],
    );
    const view = useMemo<TableViewArgs>(
      () => (props.modelBacked ? { search: searchArgs } : {}),
      [props.modelBacked, searchArgs],
    );
    const {
      download_as,
      download_geojson,
      get_row_ids,
      get_data_url,
      calculate_top_k_rows,
      preview_column,
    } = props;
    const functions = useMemo(() => {
      function scoped<Args extends object, Result>(
        fn: (args: Args) => Promise<Result>,
      ) {
        return (args: Args) => fn({ ...args, ...view });
      }
      return {
        download_as: scoped(download_as),
        download_geojson: scoped(download_geojson),
        get_row_ids: get_row_ids && scoped(get_row_ids),
        get_data_url: get_data_url && scoped(get_data_url),
        calculate_top_k_rows:
          calculate_top_k_rows && scoped(calculate_top_k_rows),
        preview_column: preview_column && scoped(preview_column),
      };
    }, [
      view,
      download_as,
      download_geojson,
      get_row_ids,
      get_data_url,
      calculate_top_k_rows,
      preview_column,
    ]);

    // Data loading
    const { data, error, isPending, isFetching } = useAsyncData<{
      rows: T[];
      alwaysSanitizeHtml: boolean;
      rawRows?: T[];
      totalRows: number | TooManyRows;
      hasNextPage?: boolean;
      cellStyles: CellStyleState | undefined | null;
      cellHoverTexts?: Record<string, Record<string, string | null>> | null;
    }>(async () => {
      const alwaysSanitizeHtml = !hasTrustedNotebookContext(outputCell);
      // If there is no data, return an empty array
      if (props.totalRows === 0) {
        return {
          rows: Arrays.EMPTY,
          alwaysSanitizeHtml,
          totalRows: 0,
          cellStyles: {},
        };
      }

      // Table data is a url string or an array of objects
      let tableData = props.data;
      let rawTableData: TableData<T> | undefined | null = props.rawData;
      let totalRows = props.totalRows;
      let hasNextPage: boolean | undefined;
      let cellStyles = props.cellStyles;
      let cellHoverTexts = props.cellHoverTexts;
      let rowIds: number[] | null | undefined;

      const pageSizeChanged = paginationState.pageSize !== props.pageSize;

      // If it is just the first page and no search query,
      // we can show the initial page.
      const canShowInitialPage =
        searchQuery === "" &&
        paginationState.pageIndex === 0 &&
        filters.length === 0 &&
        sorting.length === 0 &&
        !props.lazy &&
        !pageSizeChanged;

      if (canShowInitialPage) {
        // Legacy tables select by position in the most recent search.
        if (!props.modelBacked) {
          void search<T>(searchArgs).catch((error) => {
            Logger.error(error);
          });
        }
      } else {
        const searchResults = await search<T>(searchArgs);
        rowIds = searchResults.row_ids;
        tableData = searchResults.data;
        rawTableData = searchResults.raw_data;
        totalRows = searchResults.total_rows;
        hasNextPage = searchResults.has_next_page ?? undefined;
        cellStyles = searchResults.cell_styles || {};
        cellHoverTexts = searchResults.cell_hover_texts || {};
      }
      const [data, rawData] = await loadTableAndRawData(
        tableData,
        rawTableData,
        outputCell,
      );
      return {
        rows: withRowIds(data, rowIds),
        alwaysSanitizeHtml,
        rawRows: rawData,
        totalRows: totalRows,
        hasNextPage,
        cellStyles,
        cellHoverTexts,
      };
    }, [
      searchArgs,
      search,
      useDeepCompareMemoize(props.fieldTypes),
      props.data,
      props.totalRows,
      props.lazy,
      props.modelBacked,
      props.cellHoverTexts,
      props.cellStyles,
      outputCell,
    ]);

    const policy = useAtomValue(downloadSizeLimitAtom);
    const { data: sizeBytesData, isPending: sizeBytesPending } = useAsyncData<
      number | null
    >(async () => {
      if (
        !policy ||
        !props.showDownload ||
        props.lazy ||
        props.totalRows === 0
      ) {
        return null;
      }
      const result = await props.get_size_bytes(view);
      return result.size_bytes ?? null;
    }, [
      policy,
      props.showDownload,
      props.get_size_bytes,
      props.lazy,
      props.totalRows,
      searchQuery,
      useDeepCompareMemoize(filters),
      useDeepCompareMemoize(sorting),
    ]);
    const sizeBytes = sizeBytesData ?? null;
    const sizeBytesIsLoading =
      !!policy && props.showDownload && sizeBytesPending;

    const getRow = useCallback(
      async (rowId: number) => {
        const result = await search<T>({
          ...searchArgs,
          page_number: rowId,
          page_size: 1,
          // Do not clamp number of columns since we are viewing a single row
          max_columns: null,
        });
        const loadedData = await loadTableData(result.data, outputCell);
        return {
          rows: withRowIds(loadedData, result.row_ids),
        };
      },
      [search, searchArgs, outputCell],
    );

    const [previousTotalRows, setPreviousTotalRows] = useState(data?.totalRows);
    if (previousTotalRows !== data?.totalRows) {
      setPreviousTotalRows(data?.totalRows);
      setPaginationState((state) =>
        state.pageIndex === 0 ? state : { ...state, pageIndex: 0 },
      );
    }

    // Column summaries
    const { data: columnSummaries, error: columnSummariesError } = useAsyncData<
      ColumnSummaries<T>
    >(async () => {
      // TODO: props.get_column_summaries is always true,
      // so we are unable to detect if the function is registered
      // Column summaries come from a kernel RPC, absent in static exports.
      const isStatic = isStaticNotebook();
      if (props.totalRows === 0 || !props.showColumnSummaries || isStatic) {
        return {
          data: null,
          stats: {},
          bin_values: {},
          value_counts: {},
          show_charts: false,
        };
      }
      return props.get_column_summaries(view);
    }, [
      props.get_column_summaries,
      props.showColumnSummaries,
      filters,
      searchQuery,
      props.totalRows,
      props.data,
    ]);

    useEffect(() => {
      if (columnSummariesError) {
        Logger.error(columnSummariesError);
      }
    }, [columnSummariesError]);

    if (isPending) {
      return (
        <DelayMount milliseconds={200}>
          <LoadingTable
            pageSize={
              props.totalRows !== TOO_MANY_ROWS && props.totalRows > 0
                ? Math.min(props.totalRows, props.pageSize)
                : props.pageSize
            }
          />
        </DelayMount>
      );
    }

    let errorComponent: React.ReactNode = null;
    if (error) {
      Logger.error(error);
      errorComponent = !isStaticNotebook() && (
        <Alert variant="destructive" className="mb-2">
          <AlertTitle>Error</AlertTitle>
          <div className="text-md">
            {error.message || "An unknown error occurred"}
          </div>
        </Alert>
      );
    }

    const toggleDisplayHeader = () => {
      setDisplayHeader(!displayHeader);
    };

    const dataTable = (
      <DataTableComponent
        {...props}
        {...functions}
        data={data?.rows ?? Arrays.EMPTY}
        alwaysSanitizeHtml={data?.alwaysSanitizeHtml ?? true}
        rawData={data?.rawRows}
        columnSummaries={columnSummaries}
        sorting={sorting}
        setSorting={handleSortingChange}
        searchQuery={searchQuery}
        setSearchQuery={handleSearchQueryChange}
        filters={filters}
        setFilters={handleFiltersChange}
        reloading={isFetching && !isPending}
        totalRows={data?.totalRows ?? props.totalRows}
        hasNextPage={
          props.lazy ? !error && (data?.hasNextPage ?? false) : undefined
        }
        sizeBytes={sizeBytes}
        sizeBytesIsLoading={sizeBytesIsLoading}
        paginationState={paginationState}
        setPaginationState={setPaginationState}
        cellStyles={data?.cellStyles ?? props.cellStyles}
        cellHoverTexts={
          (data?.cellHoverTexts ?? props.cellHoverTexts) as Record<
            string,
            Record<string, string | null>
          > | null
        }
        toggleDisplayHeader={toggleDisplayHeader}
        isChartBuilderOpen={displayHeader}
        getRow={getRow}
        cellId={cellId}
        maxHeight={props.maxHeight}
      />
    );

    return (
      <>
        {errorComponent}
        {props.showChartBuilder ? (
          <TablePanel
            displayHeader={displayHeader}
            onCloseChartBuilder={() => setDisplayHeader(false)}
            data={data?.rows || []}
            columns={props.totalColumns}
            totalRows={props.totalRows}
            dataTable={dataTable}
            getDataUrl={functions.get_data_url}
            fieldTypes={props.fieldTypes}
            rowHeaders={props.rowHeaders}
            cellId={cellId}
          />
        ) : (
          dataTable
        )}
      </>
    );
  },
);
LoadingDataTableComponent.displayName = "LoadingDataTableComponent";

const DataTableComponent = ({
  label,
  data,
  alwaysSanitizeHtml,
  rawData,
  totalRows,
  hasNextPage,
  sizeBytes,
  sizeBytesIsLoading,
  maxColumns,
  pagination,
  selection: requestedSelection,
  value,
  showFilters,
  showDownload,
  showPageSizeSelector,
  showColumnExplorer,
  showRowExplorer,
  showChartBuilder,
  showDataTypes: requestedShowDataTypes,
  rowHeaders,
  fieldTypes,
  paginationState,
  setPaginationState,
  download_as,
  download_geojson,
  get_export_metadata: getExportMetadata,
  columnSummaries,
  className,
  setValue,
  sorting,
  setSorting,
  showSearch,
  searchQuery,
  setSearchQuery,
  filters,
  setFilters,
  reloading,
  freezeColumnsLeft,
  freezeColumnsRight,
  hiddenColumns,
  textJustifyColumns,
  wrappedColumns,
  columnWidths,
  headerTooltip,
  totalColumns,
  get_row_ids,
  cellStyles,
  hoverTemplate,
  cellHoverTexts,
  toggleDisplayHeader,
  isChartBuilderOpen,
  calculate_top_k_rows,
  preview_column,
  getRow,
  cellId,
  maxHeight,
}: DataTableProps<unknown> &
  DataTableSearchProps & {
    data: unknown[];
    alwaysSanitizeHtml: boolean;
    rawData?: unknown[];
    columnSummaries?: ColumnSummaries;
    getRow: (rowIdx: number) => Promise<GetRowResult>;
    sizeBytes?: number | null;
    sizeBytesIsLoading?: boolean;
  }): JSX.Element => {
  const id = useId();
  const downloadAs = useCallback<DownloadAsArgs>(
    (request) => {
      const { format, ...options } = request;
      return format === "geojson"
        ? download_geojson({ format, ...options })
        : download_as({ format, ...options });
    },
    [download_as, download_geojson],
  );
  const { locale } = useLocale();
  const [viewedRowIdx, setViewedRowIdx] = useState(0);
  const { isPanelOpen, isAnyPanelOpen, togglePanel, panelType, setPanelType } =
    usePanelOwnership(id, cellId);

  const isStatic = isStaticNotebook();

  const chartSpecModel = useMemo(() => {
    if (!columnSummaries) {
      return ColumnChartSpecModel.EMPTY;
    }
    if (!fieldTypes || !columnSummaries.stats) {
      return ColumnChartSpecModel.EMPTY;
    }
    const fieldTypesWithoutExternalTypes = toFieldTypes(fieldTypes);

    return new ColumnChartSpecModel({
      data: columnSummaries.data || [],
      fieldTypes: fieldTypesWithoutExternalTypes,
      stats: columnSummaries.stats,
      binValues: columnSummaries.bin_values,
      valueCounts: columnSummaries.value_counts,
      opts: {
        includeCharts: columnSummaries.show_charts,
      },
    });
  }, [fieldTypes, columnSummaries]);

  const rowHeaderNames = new Set(rowHeaders.map(([name]) => name));
  const fieldTypesOrInferred =
    fieldTypes ??
    inferFieldTypes(data).filter(
      ([name]) => name !== INDEX_COLUMN_NAME && !rowHeaderNames.has(name),
    );

  const memoizedUnclampedFieldTypes =
    useDeepCompareMemoize(fieldTypesOrInferred);

  const memoizedClampedFieldTypes = useMemo(() => {
    if (maxColumns === "all") {
      return memoizedUnclampedFieldTypes;
    }
    return memoizedUnclampedFieldTypes.slice(0, maxColumns);
  }, [maxColumns, memoizedUnclampedFieldTypes]);

  // Compute max fractional digits per numeric column for consistent formatting.
  const computedFractionDigits = useMemo(() => {
    const result: Record<string, number> = {};
    if (data && data.length > 0) {
      for (const [colName, types] of memoizedClampedFieldTypes) {
        if (types[0] === "number") {
          let maxDecimals = 0;
          for (const row of data) {
            const val = (row as Record<string, unknown>)[colName];
            if (typeof val === "number" && Number.isFinite(val)) {
              const str = String(val);
              const dotIdx = str.indexOf(".");
              if (dotIdx !== -1) {
                maxDecimals = Math.max(maxDecimals, str.length - dotIdx - 1);
              }
            }
          }
          result[colName] = maxDecimals;
        }
      }
    }
    return result;
  }, [data, memoizedClampedFieldTypes]);

  const memoizedRowHeaders = useDeepCompareMemoize(rowHeaders);
  const memoizedTextJustifyColumns = useDeepCompareMemoize(textJustifyColumns);
  const memoizedWrappedColumns = useDeepCompareMemoize(wrappedColumns);
  const memoizedColumnWidths = useDeepCompareMemoize(columnWidths);
  const memoizedChartSpecModel = useDeepCompareMemoize(chartSpecModel);
  const fractionDigitsByColumn = useDeepCompareMemoize(computedFractionDigits);
  const shownColumns = memoizedClampedFieldTypes.length;

  // Only show data types when they are explicitly supplied.
  const showDataTypes = Boolean(fieldTypes && requestedShowDataTypes);

  // Row/cell selection writes back to the kernel, absent in static exports.
  const selection = isStatic ? null : requestedSelection;

  const columns = useMemo(
    () =>
      generateColumns({
        alwaysSanitizeHtml,
        rowHeaders: memoizedRowHeaders,
        selection: selection,
        chartSpecModel: memoizedChartSpecModel,
        fieldTypes: memoizedClampedFieldTypes,
        textJustifyColumns: memoizedTextJustifyColumns,
        wrappedColumns: memoizedWrappedColumns,
        columnWidths: memoizedColumnWidths,
        headerTooltip: headerTooltip,
        // Only show data types if they are explicitly set
        showDataTypes: showDataTypes,
        calculateTopKRows: calculate_top_k_rows,
        fractionDigitsByColumn: fractionDigitsByColumn,
      }),
    [
      alwaysSanitizeHtml,
      selection,
      showDataTypes,
      memoizedChartSpecModel,
      memoizedRowHeaders,
      memoizedClampedFieldTypes,
      memoizedTextJustifyColumns,
      memoizedWrappedColumns,
      memoizedColumnWidths,
      headerTooltip,
      calculate_top_k_rows,
      fractionDigitsByColumn,
    ],
  );

  const rowSelection = useMemo(
    () => Object.fromEntries((value || []).map((v) => [v, true])),
    [value],
  );

  const handleRowSelectionChange: OnChangeFn<RowSelectionState> = useEvent(
    (updater) => {
      if (selection === "single") {
        const nextValue = Functions.asUpdater(updater)({});
        setValue(Object.keys(nextValue).slice(0, 1));
      }

      if (selection === "multi") {
        const nextValue = Functions.asUpdater(updater)(rowSelection);
        setValue(Object.keys(nextValue));
      }
    },
  );

  const setViewedRow = useEvent((rowIdx: number) => {
    setViewedRowIdx(rowIdx);

    const outOfBounds =
      rowIdx < 0 || (typeof totalRows === "number" && rowIdx >= totalRows);
    if (outOfBounds || totalRows === TOO_MANY_ROWS) {
      return;
    }

    // If the rowIdx moves to the next / previous page, update the pagination state
    const newPageIndex = getPageIndexForRow(
      rowIdx,
      paginationState.pageIndex,
      paginationState.pageSize,
    );

    if (newPageIndex !== null) {
      setPaginationState((prev) => ({
        ...prev,
        pageIndex: newPageIndex,
      }));
    }
  });

  const cellSelection = value.filter(
    (v) => v instanceof Object && v.columnName !== undefined,
  ) as CellSelectionState;

  const handleCellSelectionChange: OnChangeFn<CellSelectionState> = useEvent(
    (updater) => {
      if (selection === "single-cell") {
        const nextValue = Functions.asUpdater(updater)(cellSelection);
        // This maps to the _value in marimo/_plugins/ui/_impl/table.py I think
        setValue(nextValue.slice(0, 1));
      }

      if (selection === "multi-cell") {
        const nextValue = Functions.asUpdater(updater)(cellSelection);
        setValue(nextValue);
      }
    },
  );

  const isSelectable = selection === "multi" || selection === "single";
  const canShowColumnExplorer = showColumnExplorer && !!preview_column;

  const isInVscode = isInVscodeExtension();
  const isIslandsMode = isIslands();

  const renderTableExplorerPanel = useMemo(() => {
    if (!isAnyPanelOpen || !(showRowExplorer || canShowColumnExplorer)) {
      return undefined;
    }
    return (table: TanstackTable<unknown>) => (
      <ContextAwarePanelItem>
        <TableExplorerPanel
          rowIdx={viewedRowIdx}
          setRowIdx={setViewedRow}
          totalRows={totalRows}
          fieldTypes={memoizedUnclampedFieldTypes}
          getRow={getRow}
          isSelectable={isSelectable}
          rowSelection={rowSelection}
          handleRowSelectionChange={handleRowSelectionChange}
          previewColumn={preview_column}
          totalColumns={totalColumns}
          tableId={id}
          table={table}
          showRowExplorer={showRowExplorer && !isInVscode}
          showColumnExplorer={canShowColumnExplorer && !isInVscode}
          activeTab={panelType}
          onTabChange={setPanelType}
        />
      </ContextAwarePanelItem>
    );
  }, [
    isAnyPanelOpen,
    showRowExplorer,
    canShowColumnExplorer,
    viewedRowIdx,
    setViewedRow,
    totalRows,
    memoizedUnclampedFieldTypes,
    getRow,
    isSelectable,
    rowSelection,
    handleRowSelectionChange,
    preview_column,
    totalColumns,
    id,
    isInVscode,
    panelType,
    setPanelType,
  ]);

  return (
    <>
      {/* When the totalRows is "too_many" and the pageSize is the same as the
       * number of rows, we are likely displaying all the data (could be more, but we don't know the total). */}
      {hasNextPage === undefined &&
        totalRows === TOO_MANY_ROWS &&
        paginationState.pageSize === data.length && (
          <Banner className="mb-1 rounded">
            Previewing the first {paginationState.pageSize} rows.
          </Banner>
        )}
      {shownColumns < totalColumns && shownColumns > 0 && (
        <Banner className="mb-1 rounded">
          Result clipped. Showing {shownColumns} of {totalColumns} columns.
        </Banner>
      )}
      {isStatic && typeof totalRows === "number" && data.length < totalRows && (
        <Banner className="mb-1 rounded">
          Showing the first <strong>{prettyNumber(data.length, locale)}</strong>{" "}
          of <strong>{prettyNumber(totalRows, locale)}</strong> rows. Increase
          the table's <code>page_size</code> to embed more in the static export.
        </Banner>
      )}
      {columnSummaries?.is_disabled && (
        // Note: Keep the text in sync with the constant defined in table_manager.py
        //       This hard-code can be removed when Functions can pass structural
        //       error information from the backend
        <Banner className="mb-1 rounded">
          Column summaries are unavailable. Filter your data to fewer than
          1,000,000 rows.
        </Banner>
      )}

      <ColumnChartContext value={chartSpecModel}>
        <Labeled label={label} align="top" fullWidth={true}>
          <DataTable
            data={data}
            rawData={rawData}
            columns={columns}
            className={className}
            maxHeight={maxHeight}
            sorting={sorting}
            totalRows={totalRows}
            hasNextPage={hasNextPage}
            sizeBytes={sizeBytes}
            sizeBytesIsLoading={sizeBytesIsLoading}
            totalColumns={totalColumns}
            manualSorting={true}
            setSorting={setSorting}
            pagination={pagination}
            manualPagination={true}
            selection={selection}
            paginationState={paginationState}
            setPaginationState={setPaginationState}
            rowSelection={rowSelection}
            cellSelection={cellSelection}
            cellStyling={cellStyles}
            hoverTemplate={hoverTemplate}
            cellHoverTexts={cellHoverTexts}
            downloadAs={showDownload ? downloadAs : undefined}
            getExportMetadata={showDownload ? getExportMetadata : undefined}
            showSearch={showSearch}
            searchQuery={searchQuery}
            onSearchQueryChange={setSearchQuery}
            showFilters={showFilters}
            filters={filters}
            onFiltersChange={setFilters}
            calculateTopKRows={calculate_top_k_rows}
            reloading={reloading}
            onRowSelectionChange={handleRowSelectionChange}
            freezeColumnsLeft={freezeColumnsLeft}
            freezeColumnsRight={freezeColumnsRight}
            hiddenColumns={hiddenColumns}
            onCellSelectionChange={handleCellSelectionChange}
            getRowIds={get_row_ids}
            toggleDisplayHeader={toggleDisplayHeader}
            showChartBuilder={showChartBuilder && !isIslandsMode}
            isChartBuilderOpen={isChartBuilderOpen}
            showPageSizeSelector={showPageSizeSelector}
            // Hidden in VSCode and islands because there's no panel to show
            // the table explorer.
            showTableExplorer={
              (showRowExplorer || canShowColumnExplorer) &&
              !isInVscode &&
              !isIslandsMode
            }
            togglePanel={togglePanel}
            isPanelOpen={isPanelOpen}
            isAnyPanelOpen={isAnyPanelOpen}
            viewedRowIdx={viewedRowIdx}
            onViewedRowChange={(rowIdx) => setViewedRowIdx(rowIdx)}
            renderTableExplorerPanel={renderTableExplorerPanel}
          />
        </Labeled>
      </ColumnChartContext>
    </>
  );
};

/**
 * Common providers for data tables
 */
export const TableProviders: React.FC<{ children: React.ReactNode }> = ({
  children,
}) => {
  return (
    <ErrorBoundary>
      <Provider store={store}>
        <SlotzProvider controller={slotsController}>{children}</SlotzProvider>
      </Provider>
    </ErrorBoundary>
  );
};
