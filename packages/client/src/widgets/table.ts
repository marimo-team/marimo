/* Copyright 2026 Marimo. All rights reserved. */
// Generated from marimo/_plugins/ui/_contracts. Do not edit.
// Regenerate with: pnpm --dir packages/client codegen:widgets

import * as zod from "zod";

const SortArgsShape = {
  /** Column name. The table skips missing and geometry columns. */
  by: zod
    .string()
    .describe("Column name. The table skips missing and geometry columns."),
  /** Sort from high to low. False selects ascending order. */
  descending: zod
    .boolean()
    .describe("Sort from high to low. False selects ascending order."),
};

/** One key in a multi-column sort. */
export const SortArgs: zod.ZodObject<typeof SortArgsShape> = zod
  .strictObject(SortArgsShape)
  .describe("One key in a multi-column sort.");

export type SortArgs = zod.input<typeof SortArgs>;
/** One key in a multi-column sort. */
export type SortArgsOutput = zod.output<typeof SortArgs>;

export const filterConditionTypeDefault = `condition`;
export const filterConditionValueDefault = null;
export const filterConditionNegateDefault = false;

const FilterConditionShape = {
  /** Name of the column to test. */
  column_id: zod.string().describe("Name of the column to test."),
  /** Comparison to apply. Choose an operator supported by the column type. */
  operator: zod
    .enum([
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
    ])
    .describe(
      "Comparison to apply. Choose an operator supported by the column type.",
    ),
  /** Marks a single comparison. */
  type: zod
    .literal("condition")
    .default(filterConditionTypeDefault)
    .meta({ title: "Type", description: "Marks a single comparison." }),
  /** Use a list for 'in' or 'not_in', an object with min and max for 'between', or a scalar for other comparisons. Omit for tests such as 'is_null'. */
  value: zod
    .union([zod.unknown(), zod.null()])
    .default(filterConditionValueDefault)
    .describe(
      "Use a list for 'in' or 'not_in', an object with min and max for 'between', or a scalar for other comparisons. Omit for tests such as 'is_null'.",
    ),
  /** Invert the comparison. Defaults to false. */
  negate: zod
    .boolean()
    .default(filterConditionNegateDefault)
    .describe("Invert the comparison. Defaults to false."),
};

/** A comparison against one column. */
export const FilterCondition: zod.ZodObject<typeof FilterConditionShape> = zod
  .strictObject(FilterConditionShape)
  .describe("A comparison against one column.");

export type FilterCondition = zod.input<typeof FilterCondition>;
/** A comparison against one column. */
export type FilterConditionOutput = zod.output<typeof FilterCondition>;

export const filterGroupTypeDefault = `group`;
export const filterGroupOperatorDefault = `and`;
export const filterGroupNegateDefault = false;

/**
 * By default all children must match. Use 'or' to accept any match.
 */
export type FilterGroupOperator =
  (typeof FilterGroupOperator)[keyof typeof FilterGroupOperator];

export const FilterGroupOperator = {
  and: "and",
  or: "or",
} as const;

export type FilterGroup = {
  /** Conditions or nested groups to combine. An empty group adds no filter. */
  children: (FilterCondition | FilterGroup)[];
  /** Marks a group of filters. */
  type?: "group";
  /** By default all children must match. Use 'or' to accept any match. */
  operator?: FilterGroupOperator;
  /** Invert the combined result. Defaults to false. */
  negate?: boolean;
};

const FilterGroupShape = {
  /** Conditions or nested groups to combine. An empty group adds no filter. */
  children: zod
    .array(zod.union([FilterCondition, zod.lazy(() => FilterGroup)]))
    .describe(
      "Conditions or nested groups to combine. An empty group adds no filter.",
    ),
  /** Marks a group of filters. */
  type: zod
    .literal("group")
    .default(filterGroupTypeDefault)
    .meta({ title: "Type", description: "Marks a group of filters." }),
  /** By default all children must match. Use 'or' to accept any match. */
  operator: zod
    .enum(["and", "or"])
    .default(filterGroupOperatorDefault)
    .describe(
      "By default all children must match. Use 'or' to accept any match.",
    ),
  /** Invert the combined result. Defaults to false. */
  negate: zod
    .boolean()
    .default(filterGroupNegateDefault)
    .describe("Invert the combined result. Defaults to false."),
};

/** A logical combination of conditions and nested groups. */
export const FilterGroup: zod.ZodType<FilterGroup, FilterGroup> = zod
  .strictObject(FilterGroupShape)
  .describe("A logical combination of conditions and nested groups.");
/** A logical combination of conditions and nested groups. */
export type FilterGroupOutput = zod.output<typeof FilterGroup>;

export const searchTableArgsQueryDefault = null;
export const searchTableArgsSortDefault = null;
export const searchTableArgsFiltersDefault = null;
export const searchTableArgsLimitDefault = null;
export const searchTableArgsMaxColumnsDefault = `inherit`;

const SearchTableArgsShape = {
  /** Maximum number of rows per page. */
  page_size: zod.int().describe("Maximum number of rows per page."),
  /** Zero-based page number. */
  page_number: zod.int().describe("Zero-based page number."),
  /** Search across columns after applying filters. Omit or use null or empty text to skip. */
  query: zod
    .union([zod.string(), zod.null()])
    .default(searchTableArgsQueryDefault)
    .describe(
      "Search across columns after applying filters. Omit or use null or empty text to skip.",
    ),
  /** Sort keys in priority order. Omit or use null or an empty list to preserve the result order. */
  sort: zod
    .union([zod.array(SortArgs), zod.null()])
    .default(searchTableArgsSortDefault)
    .describe(
      "Sort keys in priority order. Omit or use null or an empty list to preserve the result order.",
    ),
  /** Keep rows that match this group. Omit or use null for no filters. The table skips unsupported conditions. */
  filters: zod
    .union([FilterGroup, zod.null()])
    .default(searchTableArgsFiltersDefault)
    .describe(
      "Keep rows that match this group. Omit or use null for no filters. The table skips unsupported conditions.",
    ),
  /** Reserved. The table ignores this field. Use page_size to bound the result. */
  limit: zod
    .union([zod.int(), zod.null()])
    .default(searchTableArgsLimitDefault)
    .describe(
      "Reserved. The table ignores this field. Use page_size to bound the result.",
    ),
  /** Maximum number of data columns to return. Omit or use 'inherit' for the configured limit. Use null for all columns. The table preserves the row ID column. */
  max_columns: zod
    .union([zod.int(), zod.literal("inherit"), zod.null()])
    .default(searchTableArgsMaxColumnsDefault)
    .describe(
      "Maximum number of data columns to return. Omit or use 'inherit' for the configured limit. Use null for all columns. The table preserves the row ID column.",
    ),
};

/** Search parameters for one table view. */
export const SearchTableArgs: zod.ZodObject<typeof SearchTableArgsShape> = zod
  .strictObject(SearchTableArgsShape)
  .describe("Search parameters for one table view.");

export type SearchTableArgs = zod.input<typeof SearchTableArgs>;
/** Search parameters for one table view. */
export type SearchTableArgsOutput = zod.output<typeof SearchTableArgs>;

export const calculateTopKRowsArgsSearchDefault = null;

const CalculateTopKRowsArgsShape = {
  /** Name of the column. */
  column: zod.string().describe("Name of the column."),
  /** Maximum number of distinct values to return. */
  k: zod.int().describe("Maximum number of distinct values to return."),
  /** Use the filters, query and sort across all pages. Omit or use null for the full table. */
  search: zod
    .union([SearchTableArgs, zod.null()])
    .default(calculateTopKRowsArgsSearchDefault)
    .describe(
      "Use the filters, query and sort across all pages. Omit or use null for the full table.",
    ),
};

export const CalculateTopKRowsArgs: zod.ZodObject<
  typeof CalculateTopKRowsArgsShape
> = zod.strictObject(CalculateTopKRowsArgsShape);

export type CalculateTopKRowsArgs = zod.input<typeof CalculateTopKRowsArgs>;
export type CalculateTopKRowsArgsOutput = zod.output<
  typeof CalculateTopKRowsArgs
>;

const CalculateTopKRowsResponseShape = {
  /** Pairs of column values and their counts, most frequent first. */
  data: zod
    .array(zod.tuple([zod.unknown(), zod.int()]))
    .describe("Pairs of column values and their counts, most frequent first."),
};

export const CalculateTopKRowsResponse: zod.ZodObject<
  typeof CalculateTopKRowsResponseShape
> = zod.object(CalculateTopKRowsResponseShape);

export type CalculateTopKRowsResponse = zod.input<
  typeof CalculateTopKRowsResponse
>;
export type CalculateTopKRowsResponseOutput = zod.output<
  typeof CalculateTopKRowsResponse
>;

const CellSelectionShape = {
  /** Nonnegative source row ID as a decimal string without leading zeros. */
  rowId: zod
    .string()
    .describe(
      "Nonnegative source row ID as a decimal string without leading zeros.",
    ),
  /** Exact name of the source column. */
  columnName: zod.string().describe("Exact name of the source column."),
};

/** A cell in the source table, independent of the current page. */
export const CellSelection: zod.ZodObject<typeof CellSelectionShape> = zod
  .object(CellSelectionShape)
  .describe("A cell in the source table, independent of the current page.");

export type CellSelection = zod.input<typeof CellSelection>;
/** A cell in the source table, independent of the current page. */
export type CellSelectionOutput = zod.output<typeof CellSelection>;

export const ColumnBin = zod.object({
  bin_start: zod.union([zod.number(), zod.string(), zod.null()]),
  bin_end: zod.union([zod.number(), zod.string(), zod.null()]),
  count: zod.int(),
});

export type ColumnBin = zod.input<typeof ColumnBin>;
export type ColumnBinOutput = zod.output<typeof ColumnBin>;

/** Column statistics. Unavailable statistics are null. */
export const ColumnSummaryStats = zod
  .object({
    total: zod.union([zod.int(), zod.null()]),
    nulls: zod.union([zod.int(), zod.null()]),
    unique: zod.union([zod.int(), zod.null()]),
    true: zod.union([zod.int(), zod.null()]),
    false: zod.union([zod.int(), zod.null()]),
    min: zod.union([zod.number(), zod.string(), zod.null()]),
    max: zod.union([zod.number(), zod.string(), zod.null()]),
    mean: zod.union([zod.number(), zod.string(), zod.null()]),
    median: zod.union([zod.number(), zod.string(), zod.null()]),
    std: zod.union([zod.number(), zod.string(), zod.null()]),
    p5: zod.union([zod.number(), zod.string(), zod.null()]),
    p25: zod.union([zod.number(), zod.string(), zod.null()]),
    p75: zod.union([zod.number(), zod.string(), zod.null()]),
    p95: zod.union([zod.number(), zod.string(), zod.null()]),
  })
  .describe("Column statistics. Unavailable statistics are null.");

export type ColumnSummaryStats = zod.input<typeof ColumnSummaryStats>;
/** Column statistics. Unavailable statistics are null. */
export type ColumnSummaryStatsOutput = zod.output<typeof ColumnSummaryStats>;

export const ColumnValueCount = zod.object({
  value: zod.string(),
  count: zod.int(),
});

export type ColumnValueCount = zod.input<typeof ColumnValueCount>;
export type ColumnValueCountOutput = zod.output<typeof ColumnValueCount>;

const ColumnSummariesResponseShape = {
  /** Fallback chart data URL when binning fails. */
  data: zod
    .union([zod.string(), zod.null()])
    .describe("Fallback chart data URL when binning fails."),
  /** Statistics by column name. */
  stats: zod
    .record(zod.string(), ColumnSummaryStats)
    .describe("Statistics by column name."),
  /** Histogram bins by column name. */
  bin_values: zod
    .record(zod.string(), zod.array(ColumnBin))
    .describe("Histogram bins by column name."),
  /** Frequent strings by column name. */
  value_counts: zod
    .record(zod.string(), zod.array(ColumnValueCount))
    .describe("Frequent strings by column name."),
  /** Whether to display summary charts. */
  show_charts: zod.boolean().describe("Whether to display summary charts."),
  /** True when the view exceeds the summary row limit. */
  is_disabled: zod
    .boolean()
    .describe("True when the view exceeds the summary row limit."),
};

export const ColumnSummariesResponse: zod.ZodObject<
  typeof ColumnSummariesResponseShape
> = zod.object(ColumnSummariesResponseShape);

export type ColumnSummariesResponse = zod.input<typeof ColumnSummariesResponse>;
export type ColumnSummariesResponseOutput = zod.output<
  typeof ColumnSummariesResponse
>;

export const downloadAsOptionsSeparatorDefault = null;
export const downloadAsOptionsEncodingDefault = null;
export const downloadAsOptionsDecimalCommaDefault = null;
export const downloadAsOptionsEnsureAsciiDefault = null;

const DownloadAsOptionsShape = {
  /** CSV field separator. */
  separator: zod
    .union([zod.string(), zod.null()])
    .default(downloadAsOptionsSeparatorDefault)
    .describe("CSV field separator."),
  /** CSV or TSV text encoding. */
  encoding: zod
    .union([zod.string(), zod.null()])
    .default(downloadAsOptionsEncodingDefault)
    .describe("CSV or TSV text encoding."),
  /** Use a decimal comma when supported. */
  decimal_comma: zod
    .union([zod.boolean(), zod.null()])
    .default(downloadAsOptionsDecimalCommaDefault)
    .describe("Use a decimal comma when supported."),
  /** Escape non-ASCII characters in JSON. */
  ensure_ascii: zod
    .union([zod.boolean(), zod.null()])
    .default(downloadAsOptionsEnsureAsciiDefault)
    .describe("Escape non-ASCII characters in JSON."),
};

/**
 * Per-request export options chosen in the export dialog.
 *
 * Every field is optional. A `None` field keeps the widget's default for
 * that setting.
 *
 * Args:
 *     separator (str, optional): Field separator for CSV output.
 *     encoding (str, optional): Text encoding for CSV and TSV output.
 *     decimal_comma (bool, optional): Use a comma as the decimal separator
 *         for floats. Decimal support depends on the dataframe library.
 *     ensure_ascii (bool, optional): Whether JSON output escapes
 *         non-ASCII characters.
 */
export const DownloadAsOptions: zod.ZodObject<typeof DownloadAsOptionsShape> =
  zod
    .strictObject(DownloadAsOptionsShape)
    .describe(
      "Per-request export options chosen in the export dialog.\n\nEvery field is optional. A `None` field keeps the widget's default for\nthat setting.\n\nArgs:\n    separator (str, optional): Field separator for CSV output.\n    encoding (str, optional): Text encoding for CSV and TSV output.\n    decimal_comma (bool, optional): Use a comma as the decimal separator\n        for floats. Decimal support depends on the dataframe library.\n    ensure_ascii (bool, optional): Whether JSON output escapes\n        non-ASCII characters.",
    );

export type DownloadAsOptions = zod.input<typeof DownloadAsOptions>;
/**
 * Per-request export options chosen in the export dialog.
 *
 * Every field is optional. A `None` field keeps the widget's default for
 * that setting.
 *
 * Args:
 *     separator (str, optional): Field separator for CSV output.
 *     encoding (str, optional): Text encoding for CSV and TSV output.
 *     decimal_comma (bool, optional): Use a comma as the decimal separator
 *         for floats. Decimal support depends on the dataframe library.
 *     ensure_ascii (bool, optional): Whether JSON output escapes
 *         non-ASCII characters.
 */
export type DownloadAsOptionsOutput = zod.output<typeof DownloadAsOptions>;

export const downloadAsArgsOptionsDefault = null;
export const downloadAsArgsGeometryColumnDefault = null;
export const downloadAsArgsSearchDefault = null;

const DownloadAsArgsShape = {
  /** File format. */
  format: zod.enum(["csv", "tsv", "json", "parquet"]).describe("File format."),
  /** Override export defaults for this file. */
  options: zod
    .union([DownloadAsOptions, zod.null()])
    .default(downloadAsArgsOptionsDefault)
    .describe("Override export defaults for this file."),
  /** Geometry column to use when the source has several. */
  geometry_column: zod
    .union([zod.string(), zod.null()])
    .default(downloadAsArgsGeometryColumnDefault)
    .describe("Geometry column to use when the source has several."),
  /** Use the filters, query and sort across all pages. Omit or use null for the full table. */
  search: zod
    .union([SearchTableArgs, zod.null()])
    .default(downloadAsArgsSearchDefault)
    .describe(
      "Use the filters, query and sort across all pages. Omit or use null for the full table.",
    ),
};

export const DownloadAsArgs: zod.ZodObject<typeof DownloadAsArgsShape> =
  zod.strictObject(DownloadAsArgsShape);

export type DownloadAsArgs = zod.input<typeof DownloadAsArgs>;
export type DownloadAsArgsOutput = zod.output<typeof DownloadAsArgs>;

export const downloadAsResponseUrlDefault = ``;
export const downloadAsResponseFilenameDefault = ``;
export const downloadAsResponseErrorDefault = null;
export const downloadAsResponseMissingPackagesDefault = null;
export const downloadAsResponseCodeDefault = null;
export const downloadAsResponseColumnDefault = null;

const DownloadAsResponseShape = {
  /** File URL. Empty on failure. */
  url: zod
    .string()
    .default(downloadAsResponseUrlDefault)
    .describe("File URL. Empty on failure."),
  /** Suggested filename with extension. */
  filename: zod
    .string()
    .default(downloadAsResponseFilenameDefault)
    .describe("Suggested filename with extension."),
  /** Failure message, or null on success. */
  error: zod
    .union([zod.string(), zod.null()])
    .default(downloadAsResponseErrorDefault)
    .describe("Failure message, or null on success."),
  /** Packages needed to retry the request. */
  missing_packages: zod
    .union([zod.array(zod.string()), zod.null()])
    .default(downloadAsResponseMissingPackagesDefault)
    .describe("Packages needed to retry the request."),
  /** Geometry export failure category. */
  code: zod
    .union([
      zod.enum([
        "geometry_required",
        "invalid_geometry",
        "invalid_metadata",
        "unsupported_representation",
        "unsupported_version",
        "missing_packages",
        "missing_crs",
        "conversion_failed",
      ]),
      zod.null(),
    ])
    .default(downloadAsResponseCodeDefault)
    .describe("Geometry export failure category."),
  /** Name of the column. */
  column: zod
    .union([zod.string(), zod.null()])
    .default(downloadAsResponseColumnDefault)
    .describe("Name of the column."),
};

export const DownloadAsResponse: zod.ZodObject<typeof DownloadAsResponseShape> =
  zod.object(DownloadAsResponseShape);

export type DownloadAsResponse = zod.input<typeof DownloadAsResponse>;
export type DownloadAsResponseOutput = zod.output<typeof DownloadAsResponse>;

export const downloadGeoJSONArgsOptionsDefault = null;
export const downloadGeoJSONArgsGeometryColumnDefault = null;
export const downloadGeoJSONArgsSearchDefault = null;

const DownloadGeoJSONArgsShape = {
  /** File format. */
  format: zod
    .literal("geojson")
    .meta({ title: "Format", description: "File format." }),
  /** Override export defaults for this file. */
  options: zod
    .union([DownloadAsOptions, zod.null()])
    .default(downloadGeoJSONArgsOptionsDefault)
    .describe("Override export defaults for this file."),
  /** Geometry column to use when the source has several. */
  geometry_column: zod
    .union([zod.string(), zod.null()])
    .default(downloadGeoJSONArgsGeometryColumnDefault)
    .describe("Geometry column to use when the source has several."),
  /** Use the filters, query and sort across all pages. Omit or use null for the full table. */
  search: zod
    .union([SearchTableArgs, zod.null()])
    .default(downloadGeoJSONArgsSearchDefault)
    .describe(
      "Use the filters, query and sort across all pages. Omit or use null for the full table.",
    ),
};

export const DownloadGeoJSONArgs: zod.ZodObject<
  typeof DownloadGeoJSONArgsShape
> = zod.strictObject(DownloadGeoJSONArgsShape);

export type DownloadGeoJSONArgs = zod.input<typeof DownloadGeoJSONArgs>;
export type DownloadGeoJSONArgsOutput = zod.output<typeof DownloadGeoJSONArgs>;

/** Utility type for functions that take no arguments. */
export const EmptyArgs = zod
  .strictObject({})
  .describe("Utility type for functions that take no arguments.");

export type EmptyArgs = zod.input<typeof EmptyArgs>;
/** Utility type for functions that take no arguments. */
export type EmptyArgsOutput = zod.output<typeof EmptyArgs>;

/**
 * Geometry declared by the export source.
 *
 * Args:
 *     name (str): Name of the geometry column.
 *     encoding (GeometryEncoding): Declared value encoding.
 *     crs (str | dict[str, Any] | None): Declared CRS, when available.
 */
export const GeometryExportColumn = zod
  .object({
    name: zod.string(),
    encoding: zod.enum(["objects", "wkb", "wkt", "other"]),
    crs: zod.union([
      zod.string(),
      zod.record(zod.string(), zod.unknown()),
      zod.null(),
    ]),
  })
  .describe(
    "Geometry declared by the export source.\n\nArgs:\n    name (str): Name of the geometry column.\n    encoding (GeometryEncoding): Declared value encoding.\n    crs (str | dict[str, Any] | None): Declared CRS, when available.",
  );

export type GeometryExportColumn = zod.input<typeof GeometryExportColumn>;
/**
 * Geometry declared by the export source.
 *
 * Args:
 *     name (str): Name of the geometry column.
 *     encoding (GeometryEncoding): Declared value encoding.
 *     crs (str | dict[str, Any] | None): Declared CRS, when available.
 */
export type GeometryExportColumnOutput = zod.output<
  typeof GeometryExportColumn
>;

const FormatEligibilityShape = {
  /** Whether the source supports this format. */
  available: zod.boolean().describe("Whether the source supports this format."),
  /** Why the format is unavailable. */
  reason: zod
    .union([zod.string(), zod.null()])
    .describe("Why the format is unavailable."),
  /** Packages needed to enable this format. */
  missing_packages: zod
    .array(zod.string())
    .describe("Packages needed to enable this format."),
};

export const FormatEligibility: zod.ZodObject<typeof FormatEligibilityShape> =
  zod.object(FormatEligibilityShape);

export type FormatEligibility = zod.input<typeof FormatEligibility>;
export type FormatEligibilityOutput = zod.output<typeof FormatEligibility>;

const ExportMetadataResponseShape = {
  /** Geometry columns in the full source schema. */
  geometry_columns: zod
    .array(GeometryExportColumn)
    .describe("Geometry columns in the full source schema."),
  /** Primary geometry declared by the source, if valid. */
  primary_geometry_column: zod
    .union([zod.string(), zod.null()])
    .describe("Primary geometry declared by the source, if valid."),
  /** Primary or sole geometry. Otherwise ask the user to choose. */
  default_geometry_column: zod
    .union([zod.string(), zod.null()])
    .describe("Primary or sole geometry. Otherwise ask the user to choose."),
  /** Availability by geometry-aware export format. */
  formats: zod
    .record(zod.string(), FormatEligibility)
    .describe("Availability by geometry-aware export format."),
};

export const ExportMetadataResponse: zod.ZodObject<
  typeof ExportMetadataResponseShape
> = zod.object(ExportMetadataResponseShape);

export type ExportMetadataResponse = zod.input<typeof ExportMetadataResponse>;
export type ExportMetadataResponseOutput = zod.output<
  typeof ExportMetadataResponse
>;

const GetDataUrlResponseShape = {
  /** URL of the chart data for this view. */
  data_url: zod.string().describe("URL of the chart data for this view."),
  /** File format. */
  format: zod.enum(["csv", "json", "arrow"]).describe("File format."),
};

export const GetDataUrlResponse: zod.ZodObject<typeof GetDataUrlResponseShape> =
  zod.object(GetDataUrlResponseShape);

export type GetDataUrlResponse = zod.input<typeof GetDataUrlResponse>;
export type GetDataUrlResponseOutput = zod.output<typeof GetDataUrlResponse>;

export const getRowIdsResponseErrorDefault = null;

const GetRowIdsResponseShape = {
  /** Source row IDs. Empty on error or when all_rows is true. */
  row_ids: zod
    .array(zod.int())
    .describe("Source row IDs. Empty on error or when all_rows is true."),
  /** True when the matches cover the dense range from zero to the row count minus one. */
  all_rows: zod
    .boolean()
    .describe(
      "True when the matches cover the dense range from zero to the row count minus one.",
    ),
  /** Reason the row ID lookup failed. Null on success. */
  error: zod
    .union([zod.string(), zod.null()])
    .default(getRowIdsResponseErrorDefault)
    .describe("Reason the row ID lookup failed. Null on success."),
};

/** Source rows for a select-all action. Check error before using the IDs. */
export const GetRowIdsResponse: zod.ZodObject<typeof GetRowIdsResponseShape> =
  zod
    .object(GetRowIdsResponseShape)
    .describe(
      "Source rows for a select-all action. Check error before using the IDs.",
    );

export type GetRowIdsResponse = zod.input<typeof GetRowIdsResponse>;
/** Source rows for a select-all action. Check error before using the IDs. */
export type GetRowIdsResponseOutput = zod.output<typeof GetRowIdsResponse>;

export const getSizeBytesResponseSizeBytesDefault = null;

const GetSizeBytesResponseShape = {
  /** Estimated size in bytes, or null when unknown. */
  size_bytes: zod
    .union([zod.int(), zod.null()])
    .default(getSizeBytesResponseSizeBytesDefault)
    .describe("Estimated size in bytes, or null when unknown."),
};

export const GetSizeBytesResponse: zod.ZodObject<
  typeof GetSizeBytesResponseShape
> = zod.object(GetSizeBytesResponseShape);

export type GetSizeBytesResponse = zod.input<typeof GetSizeBytesResponse>;
export type GetSizeBytesResponseOutput = zod.output<
  typeof GetSizeBytesResponse
>;

export const previewColumnArgsSearchDefault = null;

const PreviewColumnArgsShape = {
  /** Name of the column. */
  column: zod.string().describe("Name of the column."),
  /** Use the filters, query and sort across all pages. Omit or use null for the full table. */
  search: zod
    .union([SearchTableArgs, zod.null()])
    .default(previewColumnArgsSearchDefault)
    .describe(
      "Use the filters, query and sort across all pages. Omit or use null for the full table.",
    ),
};

export const PreviewColumnArgs: zod.ZodObject<typeof PreviewColumnArgsShape> =
  zod.strictObject(PreviewColumnArgsShape);

export type PreviewColumnArgs = zod.input<typeof PreviewColumnArgs>;
export type PreviewColumnArgsOutput = zod.output<typeof PreviewColumnArgs>;

const PreviewColumnResponseShape = {
  /** Vega-Lite specification encoded as JSON. */
  chart_spec: zod
    .union([zod.string(), zod.null()])
    .describe("Vega-Lite specification encoded as JSON."),
  /** Python source for the chart. */
  chart_code: zod
    .union([zod.string(), zod.null()])
    .describe("Python source for the chart."),
  /** Failure message, or null on success. */
  error: zod
    .union([zod.string(), zod.null()])
    .describe("Failure message, or null on success."),
  /** Packages needed to retry the request. */
  missing_packages: zod
    .union([zod.array(zod.string()), zod.null()])
    .describe("Packages needed to retry the request."),
  /** Statistics for the requested column, if available. */
  stats: zod
    .union([ColumnSummaryStats, zod.null()])
    .describe("Statistics for the requested column, if available."),
};

export const PreviewColumnResponse: zod.ZodObject<
  typeof PreviewColumnResponseShape
> = zod.object(PreviewColumnResponseShape);

export type PreviewColumnResponse = zod.input<typeof PreviewColumnResponse>;
export type PreviewColumnResponseOutput = zod.output<
  typeof PreviewColumnResponse
>;

export const searchTableResponseCellStylesDefault = null;
export const searchTableResponseCellHoverTextsDefault = null;
export const searchTableResponseRawDataDefault = null;
export const searchTableResponseHasNextPageDefault = null;
export const searchTableResponseRowIdsDefault = null;

const SearchTableResponseShape = {
  /** Formatted rows encoded as JSON. */
  data: zod.string().describe("Formatted rows encoded as JSON."),
  /** Matches across all pages. 'too_many' means the count is unavailable. */
  total_rows: zod
    .union([zod.int(), zod.literal("too_many")])
    .describe(
      "Matches across all pages. 'too_many' means the count is unavailable.",
    ),
  /** CSS properties by row ID and column name. Null if no style function is set. */
  cell_styles: zod
    .union([
      zod.record(
        zod.string(),
        zod.record(zod.string(), zod.record(zod.string(), zod.unknown())),
      ),
      zod.null(),
    ])
    .default(searchTableResponseCellStylesDefault)
    .describe(
      "CSS properties by row ID and column name. Null if no style function is set.",
    ),
  /** Plain text by row ID and column name. Null means no hover text for the page or cell. */
  cell_hover_texts: zod
    .union([
      zod.record(
        zod.string(),
        zod.record(zod.string(), zod.union([zod.string(), zod.null()])),
      ),
      zod.null(),
    ])
    .default(searchTableResponseCellHoverTextsDefault)
    .describe(
      "Plain text by row ID and column name. Null means no hover text for the page or cell.",
    ),
  /** Unformatted JSON for the same rows as data. Null if no column format is set. */
  raw_data: zod
    .union([zod.string(), zod.null()])
    .default(searchTableResponseRawDataDefault)
    .describe(
      "Unformatted JSON for the same rows as data. Null if no column format is set.",
    ),
  /** Whether a lazy table has another page. If null, use total_rows for pagination. */
  has_next_page: zod
    .union([zod.boolean(), zod.null()])
    .default(searchTableResponseHasNextPageDefault)
    .describe(
      "Whether a lazy table has another page. If null, use total_rows for pagination.",
    ),
  /** Source positions in page order for list or dictionary data. If null, use the stable row ID column when present, or the page offset plus the row index. */
  row_ids: zod
    .union([zod.array(zod.int()), zod.null()])
    .default(searchTableResponseRowIdsDefault)
    .describe(
      "Source positions in page order for list or dictionary data. If null, use the stable row ID column when present, or the page offset plus the row index.",
    ),
};

/** One page of rows that match the search. */
export const SearchTableResponse: zod.ZodObject<
  typeof SearchTableResponseShape
> = zod
  .object(SearchTableResponseShape)
  .describe("One page of rows that match the search.");

export type SearchTableResponse = zod.input<typeof SearchTableResponse>;
/** One page of rows that match the search. */
export type SearchTableResponseOutput = zod.output<typeof SearchTableResponse>;

const TableConfigShape = {
  /** Markdown label. Null hides the label. */
  label: zod
    .union([zod.string(), zod.null()])
    .describe("Markdown label. Null hides the label."),
  /** First page as JSON text or row objects. Lazy tables start with an empty list. */
  data: zod
    .union([zod.string(), zod.array(zod.record(zod.string(), zod.unknown()))])
    .describe(
      "First page as JSON text or row objects. Lazy tables start with an empty list.",
    ),
  /** Unformatted JSON for the first page. Absent when no column format is set. */
  "raw-data": zod
    .string()
    .optional()
    .describe(
      "Unformatted JSON for the first page. Absent when no column format is set.",
    ),
  /** Rows before filtering. 'too_many' means the count is unavailable. */
  "total-rows": zod
    .union([zod.int(), zod.literal("too_many")])
    .describe(
      "Rows before filtering. 'too_many' means the count is unavailable.",
    ),
  /** Number of data columns before the column limit. Zero for a lazy table before preview. */
  "total-columns": zod
    .int()
    .describe(
      "Number of data columns before the column limit. Zero for a lazy table before preview.",
    ),
  /** Default column limit for search. 'all' removes the limit. */
  "max-columns": zod
    .union([zod.int(), zod.literal("all")])
    .describe("Default column limit for search. 'all' removes the limit."),
  /** Notice about the column limit. Empty when there is no notice. */
  "banner-text": zod
    .string()
    .describe("Notice about the column limit. Empty when there is no notice."),
  /** Show page controls. If false and the row count is known, the first page contains all rows. */
  pagination: zod
    .boolean()
    .describe(
      "Show page controls. If false and the row count is known, the first page contains all rows.",
    ),
  /** Initial number of rows per page. */
  "page-size": zod.int().describe("Initial number of rows per page."),
  /** Columns in order as [name, [marimo type, source type]]. Absent when types are unavailable. */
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
    .optional()
    .describe(
      "Columns in order as [name, [marimo type, source type]]. Absent when types are unavailable.",
    ),
  /** Select rows with 'single' or 'multi', or cells with 'single-cell' or 'multi-cell'. Absence disables selection. */
  selection: zod
    .enum(["single", "multi", "single-cell", "multi-cell"])
    .optional()
    .describe(
      "Select rows with 'single' or 'multi', or cells with 'single-cell' or 'multi-cell'. Absence disables selection.",
    ),
  /** Offer column filters when the data source supports them. */
  "show-filters": zod
    .boolean()
    .describe("Offer column filters when the data source supports them."),
  /** Offer the data download menu. */
  "show-download": zod.boolean().describe("Offer the data download menu."),
  /** Show the search box for this view. */
  "show-search": zod.boolean().describe("Show the search box for this view."),
  /** True requests statistics and charts where available. Use 'stats' or 'chart' for one kind, or false for neither. */
  "show-column-summaries": zod
    .union([zod.boolean(), zod.enum(["stats", "chart"])])
    .describe(
      "True requests statistics and charts where available. Use 'stats' or 'chart' for one kind, or false for neither.",
    ),
  /** Show data types in column headers. */
  "show-data-types": zod
    .boolean()
    .describe("Show data types in column headers."),
  /** Let the user change the number of rows per page. */
  "show-page-size-selector": zod
    .boolean()
    .describe("Let the user change the number of rows per page."),
  /** Offer the column explorer for this table. */
  "show-column-explorer": zod
    .boolean()
    .describe("Offer the column explorer for this table."),
  /** Offer the chart builder for this table. */
  "show-chart-builder": zod
    .boolean()
    .describe("Offer the chart builder for this table."),
  /** Row index columns as [name, [marimo type, source type]]. Empty for an unindexed table. */
  "row-headers": zod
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
    .describe(
      "Row index columns as [name, [marimo type, source type]]. Empty for an unindexed table.",
    ),
  /** Column names to pin to the left edge. None by default. */
  "freeze-columns-left": zod
    .array(zod.string())
    .optional()
    .describe("Column names to pin to the left edge. None by default."),
  /** Column names to pin to the right edge. None by default. */
  "freeze-columns-right": zod
    .array(zod.string())
    .optional()
    .describe("Column names to pin to the right edge. None by default."),
  /** Column names to hide initially. An empty list hides none. */
  "hidden-columns": zod
    .array(zod.string())
    .describe("Column names to hide initially. An empty list hides none."),
  /** Text alignment overrides by column name. Other columns use the default alignment. */
  "text-justify-columns": zod
    .record(zod.string(), zod.enum(["left", "center", "right"]))
    .optional()
    .describe(
      "Text alignment overrides by column name. Other columns use the default alignment.",
    ),
  /** Names of columns that wrap long text. None by default. */
  "wrapped-columns": zod
    .array(zod.string())
    .optional()
    .describe("Names of columns that wrap long text. None by default."),
  /** Fixed widths in pixels by column name. Other columns fit their content. */
  "column-widths": zod
    .record(zod.string(), zod.int())
    .optional()
    .describe(
      "Fixed widths in pixels by column name. Other columns fit their content.",
    ),
  /** Tooltip text by column name. Unlisted headers have no custom tooltip. */
  "header-tooltip": zod
    .record(zod.string(), zod.string())
    .optional()
    .describe(
      "Tooltip text by column name. Unlisted headers have no custom tooltip.",
    ),
  /** If true, use the _marimo_row_id column to identify source rows after sorting or filtering. */
  "has-stable-row-id": zod
    .boolean()
    .describe(
      "If true, use the _marimo_row_id column to identify source rows after sorting or filtering.",
    ),
  /** CSS overrides for the first page by row ID and column name. Absent without a style function. */
  "cell-styles": zod
    .record(
      zod.string(),
      zod.record(zod.string(), zod.record(zod.string(), zod.unknown())),
    )
    .optional()
    .describe(
      "CSS overrides for the first page by row ID and column name. Absent without a style function.",
    ),
  /** Row tooltip template. Replace {{name}} with the visible column value. Cell text takes precedence. */
  "hover-template": zod
    .string()
    .optional()
    .describe(
      "Row tooltip template. Replace {{name}} with the visible column value. Cell text takes precedence.",
    ),
  /** First-page tooltip text by row ID and column name. Null suppresses the cell text. */
  "cell-hover-texts": zod
    .record(
      zod.string(),
      zod.record(zod.string(), zod.union([zod.string(), zod.null()])),
    )
    .optional()
    .describe(
      "First-page tooltip text by row ID and column name. Null suppresses the cell text.",
    ),
  /** Fetch the first page with search instead of reading it from data. */
  lazy: zod
    .boolean()
    .describe(
      "Fetch the first page with search instead of reading it from data.",
    ),
  /** For lazy tables, fetch the first page on mount. Otherwise wait for a preview request. */
  preload: zod
    .boolean()
    .describe(
      "For lazy tables, fetch the first page on mount. Otherwise wait for a preview request.",
    ),
  /** Maximum body height in pixels before vertical scrolling. Omit for no height limit. */
  "max-height": zod
    .int()
    .optional()
    .describe(
      "Maximum body height in pixels before vertical scrolling. Omit for no height limit.",
    ),
};

/** Initial page, column settings and controls available to each view. */
export const TableConfig: zod.ZodObject<typeof TableConfigShape> = zod
  .object(TableConfigShape)
  .describe(
    "Initial page, column settings and controls available to each view.",
  );

export type TableConfig = zod.input<typeof TableConfig>;
/** Initial page, column settings and controls available to each view. */
export type TableConfigOutput = zod.output<typeof TableConfig>;

const TableStateShape = {
  /** Send source row IDs as integers or decimal strings for row selection, or coordinates for cell selection. Use an empty list to clear. Single modes accept at most one item. Duplicate or unknown entries are invalid. */
  value: zod
    .array(zod.union([zod.string(), zod.int(), CellSelection]))
    .describe(
      "Send source row IDs as integers or decimal strings for row selection, or coordinates for cell selection. Use an empty list to clear. Single modes accept at most one item. Duplicate or unknown entries are invalid.",
    ),
};

/** The selection shared by all views of this table. */
export const TableState: zod.ZodObject<typeof TableStateShape> = zod
  .object(TableStateShape)
  .describe("The selection shared by all views of this table.");

export type TableState = zod.input<typeof TableState>;
/** The selection shared by all views of this table. */
export type TableStateOutput = zod.output<typeof TableState>;

export const tableViewArgsSearchDefault = null;

const TableViewArgsShape = {
  /** Use the filters, query and sort across all pages. Omit or use null for the full table. */
  search: zod
    .union([SearchTableArgs, zod.null()])
    .default(tableViewArgsSearchDefault)
    .describe(
      "Use the filters, query and sort across all pages. Omit or use null for the full table.",
    ),
};

/** The search that defines the rows in one view. */
export const TableViewArgs: zod.ZodObject<typeof TableViewArgsShape> = zod
  .strictObject(TableViewArgsShape)
  .describe("The search that defines the rows in one view.");

export type TableViewArgs = zod.input<typeof TableViewArgs>;
/** The search that defines the rows in one view. */
export type TableViewArgsOutput = zod.output<typeof TableViewArgs>;

/**
 * Display tabular data and select rows or cells.
 *
 * Views share the selection. Each view keeps its own query, filters, sort order and page. Select by source row ID, even after a search. IDs are zero-based positions unless the source already supplies unique nonnegative integer IDs in _marimo_row_id. The table rejects writes when selection is disabled.
 */
export const Table = {
  id: "marimo.ui.table.v1",
  config: TableConfig,
  state: TableState,
  rpcs: {
    /**
     * Search and paginate table rows.
     *
     * The table applies filters, text search and sorting before it selects the page. Send the full search with each request. A search leaves the shared selection unchanged.
     */
    search: { args: SearchTableArgs, result: SearchTableResponse },
    /**
     * Get row IDs across all pages of a view.
     *
     * Pass the same search as the view. If all rows match, use all_rows instead of an explicit list. Check error when the count is unknown, the filtered subset exceeds one million rows or IDs are unavailable.
     */
    get_row_ids: { args: TableViewArgs, result: GetRowIdsResponse },
    /**
     * Export unformatted rows.
     *
     * Selected rows take precedence over the view. With no row selection or in cell mode, export all matching pages.
     */
    download_as: { args: DownloadAsArgs, result: DownloadAsResponse },
    /**
     * Export the selected rows or the filtered view as GeoJSON.
     *
     * Use get_export_metadata to check availability and choose a geometry column.
     */
    download_geojson: { args: DownloadGeoJSONArgs, result: DownloadAsResponse },
    /**
     * List geometry columns and available export formats.
     *
     * Uses the entire source schema, including columns outside the preview.
     */
    get_export_metadata: { args: EmptyArgs, result: ExportMetadataResponse },
    /**
     * Compute column statistics and charts across all matching rows.
     *
     * Table settings and row limits determine which summaries are available.
     */
    get_column_summaries: {
      args: TableViewArgs,
      result: ColumnSummariesResponse,
    },
    /**
     * Get chart data across all matching rows.
     *
     * The chart data includes nontrivial index columns for use as axes.
     */
    get_data_url: { args: TableViewArgs, result: GetDataUrlResponse },
    /**
     * Count frequent values for a column filter.
     *
     * Ignores filters on this column and keeps the query and other filters.
     */
    calculate_top_k_rows: {
      args: CalculateTopKRowsArgs,
      result: CalculateTopKRowsResponse,
    },
    /**
     * Preview a column across all matching rows.
     *
     * Check error and missing_packages before displaying the chart.
     */
    preview_column: { args: PreviewColumnArgs, result: PreviewColumnResponse },
    /**
     * Estimate the size of the current view.
     *
     * Use this estimate to check download limits before exporting.
     */
    get_size_bytes: { args: TableViewArgs, result: GetSizeBytesResponse },
  },
} as const;
