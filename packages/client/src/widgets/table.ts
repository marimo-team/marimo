/* Copyright 2026 Marimo. All rights reserved. */
// Generated from marimo/_plugins/ui/_contracts. Do not edit.
// Regenerate with: pnpm --dir packages/client codegen:widgets

import * as zod from "zod";

export const CellSelection = zod.object({
  rowId: zod.string(),
  columnName: zod.string(),
});

export type CellSelection = zod.input<typeof CellSelection>;
export type CellSelectionOutput = zod.output<typeof CellSelection>;

export const filterConditionTypeDefault = `condition`;
export const filterConditionValueDefault = null;
export const filterConditionNegateDefault = false;

export const FilterCondition = zod.object({
  column_id: zod.string(),
  operator: zod.enum([
    "==",
    "!=",
    "<",
    ">",
    "<=",
    ">=",
    "is_true",
    "is_false",
    "is_null",
    "is_not_null",
    "equals",
    "does_not_equal",
    "contains",
    "regex",
    "starts_with",
    "ends_with",
    "in",
    "not_in",
    "between",
    "is_empty",
  ]),
  type: zod
    .literal("condition")
    .default(filterConditionTypeDefault)
    .meta({ title: "Type" }),
  value: zod
    .union([zod.unknown(), zod.null()])
    .default(filterConditionValueDefault),
  negate: zod.boolean().default(filterConditionNegateDefault),
});

export type FilterCondition = zod.input<typeof FilterCondition>;
export type FilterConditionOutput = zod.output<typeof FilterCondition>;

export const filterGroupTypeDefault = `group`;
export const filterGroupOperatorDefault = `and`;
export const filterGroupNegateDefault = false;

export type FilterGroupOperator =
  (typeof FilterGroupOperator)[keyof typeof FilterGroupOperator];

export const FilterGroupOperator = {
  and: "and",
  or: "or",
} as const;

export type FilterGroup = {
  children: (FilterCondition | FilterGroup)[];
  type?: "group";
  operator?: FilterGroupOperator;
  negate?: boolean;
};

export const FilterGroup: zod.ZodType<FilterGroup, FilterGroup> = zod.object({
  children: zod.array(
    zod.union([FilterCondition, zod.lazy(() => FilterGroup)]),
  ),
  type: zod
    .literal("group")
    .default(filterGroupTypeDefault)
    .meta({ title: "Type" }),
  operator: zod.enum(["and", "or"]).default(filterGroupOperatorDefault),
  negate: zod.boolean().default(filterGroupNegateDefault),
});

export type FilterGroupOutput = zod.output<typeof FilterGroup>;

export const getRowIdsResponseErrorDefault = null;

export const GetRowIdsResponse = zod.object({
  row_ids: zod.array(zod.int()),
  all_rows: zod.boolean(),
  error: zod
    .union([zod.string(), zod.null()])
    .default(getRowIdsResponseErrorDefault),
});

export type GetRowIdsResponse = zod.input<typeof GetRowIdsResponse>;
export type GetRowIdsResponseOutput = zod.output<typeof GetRowIdsResponse>;

export const SortArgs = zod.object({
  by: zod.string(),
  descending: zod.boolean(),
});

export type SortArgs = zod.input<typeof SortArgs>;
export type SortArgsOutput = zod.output<typeof SortArgs>;

export const searchTableArgsQueryDefault = null;
export const searchTableArgsSortDefault = null;
export const searchTableArgsFiltersDefault = null;
export const searchTableArgsLimitDefault = null;
export const searchTableArgsMaxColumnsDefault = `inherit`;

export const SearchTableArgs = zod.object({
  page_size: zod.int(),
  page_number: zod.int(),
  query: zod
    .union([zod.string(), zod.null()])
    .default(searchTableArgsQueryDefault),
  sort: zod
    .union([zod.array(SortArgs), zod.null()])
    .default(searchTableArgsSortDefault),
  filters: zod
    .union([FilterGroup, zod.null()])
    .default(searchTableArgsFiltersDefault),
  limit: zod
    .union([zod.int(), zod.null()])
    .default(searchTableArgsLimitDefault),
  max_columns: zod
    .union([zod.int(), zod.literal("inherit"), zod.null()])
    .default(searchTableArgsMaxColumnsDefault),
});

export type SearchTableArgs = zod.input<typeof SearchTableArgs>;
export type SearchTableArgsOutput = zod.output<typeof SearchTableArgs>;

export const searchTableResponseCellStylesDefault = null;
export const searchTableResponseCellHoverTextsDefault = null;
export const searchTableResponseRawDataDefault = null;
export const searchTableResponseHasNextPageDefault = null;
export const searchTableResponseRowIdsDefault = null;

export const SearchTableResponse = zod.object({
  data: zod.string(),
  total_rows: zod.union([zod.int(), zod.literal("too_many")]),
  cell_styles: zod
    .union([
      zod.record(
        zod.string(),
        zod.record(zod.string(), zod.record(zod.string(), zod.unknown())),
      ),
      zod.null(),
    ])
    .default(searchTableResponseCellStylesDefault),
  cell_hover_texts: zod
    .union([
      zod.record(
        zod.string(),
        zod.record(zod.string(), zod.union([zod.string(), zod.null()])),
      ),
      zod.null(),
    ])
    .default(searchTableResponseCellHoverTextsDefault),
  raw_data: zod
    .union([zod.string(), zod.null()])
    .default(searchTableResponseRawDataDefault),
  has_next_page: zod
    .union([zod.boolean(), zod.null()])
    .default(searchTableResponseHasNextPageDefault),
  row_ids: zod
    .union([zod.array(zod.int()), zod.null()])
    .default(searchTableResponseRowIdsDefault),
});

export type SearchTableResponse = zod.input<typeof SearchTableResponse>;
export type SearchTableResponseOutput = zod.output<typeof SearchTableResponse>;

export const TableConfig = zod.object({
  label: zod.union([zod.string(), zod.null()]),
  data: zod.union([
    zod.string(),
    zod.array(zod.record(zod.string(), zod.unknown())),
  ]),
  "raw-data": zod.string().optional(),
  "total-rows": zod.union([zod.int(), zod.literal("too_many")]),
  "total-columns": zod.int(),
  "max-columns": zod.union([zod.int(), zod.literal("all")]),
  "banner-text": zod.string(),
  pagination: zod.boolean(),
  "page-size": zod.int(),
  "field-types": zod
    .array(
      zod.tuple([
        zod.string(),
        zod.tuple([
          zod.enum([
            "string",
            "boolean",
            "integer",
            "number",
            "date",
            "datetime",
            "time",
            "geometry",
            "unknown",
          ]),
          zod.string(),
        ]),
      ]),
    )
    .optional(),
  selection: zod
    .enum(["single", "multi", "single-cell", "multi-cell"])
    .optional(),
  "show-filters": zod.boolean(),
  "show-download": zod.boolean(),
  "show-search": zod.boolean(),
  "show-column-summaries": zod.union([
    zod.boolean(),
    zod.enum(["stats", "chart"]),
  ]),
  "show-data-types": zod.boolean(),
  "show-page-size-selector": zod.boolean(),
  "show-column-explorer": zod.boolean(),
  "show-chart-builder": zod.boolean(),
  "row-headers": zod.array(
    zod.tuple([
      zod.string(),
      zod.tuple([
        zod.enum([
          "string",
          "boolean",
          "integer",
          "number",
          "date",
          "datetime",
          "time",
          "geometry",
          "unknown",
        ]),
        zod.string(),
      ]),
    ]),
  ),
  "freeze-columns-left": zod.array(zod.string()).optional(),
  "freeze-columns-right": zod.array(zod.string()).optional(),
  "hidden-columns": zod.array(zod.string()),
  "text-justify-columns": zod
    .record(zod.string(), zod.enum(["left", "center", "right"]))
    .optional(),
  "wrapped-columns": zod.array(zod.string()).optional(),
  "column-widths": zod.record(zod.string(), zod.int()).optional(),
  "header-tooltip": zod.record(zod.string(), zod.string()).optional(),
  "has-stable-row-id": zod.boolean(),
  "cell-styles": zod
    .record(
      zod.string(),
      zod.record(zod.string(), zod.record(zod.string(), zod.unknown())),
    )
    .optional(),
  "hover-template": zod.string().optional(),
  "cell-hover-texts": zod
    .record(
      zod.string(),
      zod.record(zod.string(), zod.union([zod.string(), zod.null()])),
    )
    .optional(),
  lazy: zod.boolean(),
  preload: zod.boolean(),
  "max-height": zod.int().optional(),
});

export type TableConfig = zod.input<typeof TableConfig>;
export type TableConfigOutput = zod.output<typeof TableConfig>;

export const TableState = zod.object({
  value: zod.array(zod.union([zod.string(), zod.int(), CellSelection])),
});

export type TableState = zod.input<typeof TableState>;
export type TableStateOutput = zod.output<typeof TableState>;

export const tableViewArgsSearchDefault = null;

export const TableViewArgs = zod.object({
  search: zod
    .union([SearchTableArgs, zod.null()])
    .default(tableViewArgsSearchDefault),
});

export type TableViewArgs = zod.input<typeof TableViewArgs>;
export type TableViewArgsOutput = zod.output<typeof TableViewArgs>;

export const Table = {
  id: "marimo.ui.table.v1",
  config: TableConfig,
  state: TableState,
  rpcs: {
    search: { args: SearchTableArgs, result: SearchTableResponse },
    get_row_ids: { args: TableViewArgs, result: GetRowIdsResponse },
  },
} as const;
