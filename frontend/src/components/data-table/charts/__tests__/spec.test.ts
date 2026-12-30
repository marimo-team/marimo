/* Copyright 2026 Marimo. All rights reserved. */

import type { PositionDef } from "vega-lite/types_unstable/channeldef.js";
import { describe, expect, it } from "vitest";
import { invariant } from "@/utils/invariant";
import {
  getAggregate,
  getBinEncoding,
  getColorEncoding,
} from "../chart-spec/encodings";
import { getAxisEncoding } from "../chart-spec/spec";
import { getTooltips } from "../chart-spec/tooltips";
import { COUNT_FIELD, EMPTY_VALUE } from "../constants";
import type { ChartSchemaType } from "../schemas";
import {
  AGGREGATION_FNS,
  BIN_AGGREGATION,
  ChartType,
  NONE_VALUE,
  STRING_AGGREGATION_FNS,
} from "../types";

describe("getAxisEncoding", () => {
  it("should return correct encoding for COUNT_FIELD", () => {
    const result = getAxisEncoding(
      {
        field: COUNT_FIELD,
        selectedDataType: "number",
        aggregate: "sum",
        timeUnit: undefined,
      },
      {
        binValues: { binned: true, step: 10 },
        label: COUNT_FIELD,
        stack: true,
        chartType: ChartType.BAR,
      },
    );

    expect(result).toEqual({
      aggregate: "count",
      type: "quantitative",
      bin: { step: 10 },
      title: undefined,
      stack: true,
    });
  });

  it("should return correct encoding for numeric field with aggregation", () => {
    const result = getAxisEncoding(
      {
        field: "price",
        selectedDataType: "number",
        aggregate: "mean",
        timeUnit: undefined,
      },
      {
        binValues: undefined,
        label: "Average Price",
        stack: false,
        chartType: ChartType.BAR,
      },
    );

    expect(result).toEqual({
      field: "price",
      type: "quantitative",
      bin: undefined,
      title: "Average Price",
      stack: false,
      timeUnit: undefined,
      aggregate: "mean",
    });
  });

  it.each(["yearmonth", "hours", "yearmonthdatehours"] as const)(
    "should preserve the %s time unit in temporal axis encodings",
    (timeUnit) => {
      const result = getAxisEncoding(
        {
          field: "date",
          selectedDataType: "temporal",
          aggregate: NONE_VALUE,
          timeUnit,
        },
        {
          binValues: undefined,
          label: "Date",
          stack: undefined,
          chartType: ChartType.LINE,
        },
      );

      expect(result).toEqual({
        field: "date",
        type: "temporal",
        bin: undefined,
        title: "Date",
        stack: undefined,
        aggregate: undefined,
        timeUnit,
      });
    },
  );

  it("should return correct encoding for categorical field", () => {
    const result = getAxisEncoding(
      {
        field: "category",
        selectedDataType: "string",
        aggregate: NONE_VALUE,
        timeUnit: undefined,
      },
      {
        binValues: undefined,
        label: "Category",
        stack: true,
        chartType: ChartType.BAR,
      },
    );

    expect(result).toEqual({
      field: "category",
      type: "nominal",
      bin: undefined,
      title: "Category",
      stack: true,
      aggregate: undefined,
    });
  });

  it("should handle undefined bin values", () => {
    const result = getAxisEncoding(
      {
        field: "value",
        selectedDataType: "number",
        aggregate: "sum",
        timeUnit: undefined,
      },
      {
        binValues: undefined,
        label: "Value",
        stack: false,
        chartType: ChartType.BAR,
      },
    );

    expect((result as { bin?: unknown }).bin).toBeUndefined();
  });

  it("should handle undefined label", () => {
    const result = getAxisEncoding(
      {
        field: "value",
        selectedDataType: "number",
        aggregate: "sum",
        timeUnit: undefined,
      },
      {
        binValues: undefined,
        label: undefined,
        stack: false,
        chartType: ChartType.BAR,
      },
    );

    expect((result as { title?: string }).title).toBeUndefined();
  });

  it("should invalid aggregation for string data types", () => {
    for (const agg of AGGREGATION_FNS) {
      const result = getAxisEncoding(
        {
          field: "value",
          selectedDataType: "string",
          aggregate: agg,
          timeUnit: undefined,
        },
        {
          binValues: undefined,
          label: "Value",
          stack: false,
          chartType: ChartType.BAR,
        },
      );

      const expectedAggregate = (result as { aggregate?: string }).aggregate;

      const isStringAggregation =
        agg !== NONE_VALUE &&
        agg !== BIN_AGGREGATION &&
        STRING_AGGREGATION_FNS.includes(agg);
      expect(expectedAggregate).toBe(isStringAggregation ? agg : undefined);
    }
  });

  it("should return undefined for temporal data types", () => {
    for (const agg of AGGREGATION_FNS) {
      const result = getAxisEncoding(
        {
          field: "date",
          selectedDataType: "temporal",
          aggregate: agg,
          timeUnit: undefined,
        },
        {
          binValues: undefined,
          label: "Date",
          stack: false,
          chartType: ChartType.BAR,
        },
      );

      const expectedAggregate = (result as { aggregate?: string }).aggregate;
      expect(expectedAggregate).toBeUndefined();
    }
  });

  it("should return correct encoding for sorted data", () => {
    for (const sort of ["ascending", "descending"]) {
      const result = getAxisEncoding(
        {
          field: "value",
          selectedDataType: "number",
          sort: sort as "ascending" | "descending",
          aggregate: NONE_VALUE,
        },
        {
          binValues: undefined,
          label: "Value",
          stack: false,
          chartType: ChartType.BAR,
        },
      );

      const expectedSort = (result as { sort?: string }).sort;
      expect(expectedSort).toEqual(sort);
    }
  });
});

describe("getTooltips", () => {
  it("should return no tooltips if undefined", () => {
    const result = getTooltips({
      formValues: {
        general: {
          xColumn: {
            field: "x",
            type: "string",
            aggregate: NONE_VALUE,
          },
        },
      },
      xEncoding: { field: "x", type: "nominal" },
      yEncoding: {},
    });

    expect(result).toBeUndefined();
  });

  it("should return tooltips for x, y and colour when auto is enabled", () => {
    const autoTooltips = {
      auto: true,
      fields: [],
    };

    const formValues: ChartSchemaType = {
      general: {
        xColumn: {
          type: "string",
          aggregate: NONE_VALUE,
        },
        yColumn: {
          type: "number",
          aggregate: NONE_VALUE,
        },
        colorByColumn: {
          type: "integer",
          aggregate: NONE_VALUE,
        },
      },
      tooltips: autoTooltips,
      xAxis: { label: "X Axis" },
    };

    const xEncoding: PositionDef<string> = {
      field: "x",
      type: "nominal",
      timeUnit: "year",
      aggregate: "sum",
      bin: { step: 10 },
    };

    const result = getTooltips({
      formValues,
      xEncoding,
      yEncoding: { field: "y", type: "quantitative" },
    });

    const expected = [
      {
        field: "x",
        format: undefined,
        timeUnit: "year",
        title: "X Axis",
        aggregate: "sum",
        bin: {
          step: 10,
        },
      },
      {
        field: "y",
        format: ",.2f", // For number fields, we should use 2 decimal places
        timeUnit: undefined,
        title: undefined,
        aggregate: undefined,
      },
    ];

    expect(result).toEqual(expected);

    const resultWithColor = getTooltips({
      formValues,
      xEncoding,
      yEncoding: { field: "y", type: "quantitative" },
      colorByEncoding: { field: "color", type: "nominal" },
    });

    expect(resultWithColor).toEqual([
      ...expected,
      {
        field: "color",
        format: ",.0f", // For integer fields, we should use no decimal places
        timeUnit: undefined,
        title: undefined,
        aggregate: undefined,
      },
    ]);
  });

  it("should return no fields when auto is false", () => {
    const result = getTooltips({
      formValues: {
        general: {
          xColumn: {
            field: "x",
            type: "string",
            aggregate: NONE_VALUE,
          },
          yColumn: {
            field: "y",
            type: "number",
            aggregate: NONE_VALUE,
          },
        },
        tooltips: {
          auto: false,
          fields: [],
        },
      },
      xEncoding: { field: "x", type: "nominal" },
      yEncoding: { field: "y", type: "quantitative" },
    });

    expect(result).toEqual([]);
  });

  it("should enhance tooltips with encoding parameters when field name matches encoding field", () => {
    const formValues: ChartSchemaType = {
      general: {
        xColumn: { type: "string" as const, aggregate: NONE_VALUE },
        yColumn: { type: "number" as const, aggregate: NONE_VALUE },
        colorByColumn: {
          type: "string" as const,
          aggregate: NONE_VALUE,
        },
      },
      tooltips: {
        auto: false,
        fields: [
          { field: "category", type: "string" as const },
          { field: "revenue", type: "number" as const },
          { field: "region", type: "string" as const },
          { field: "other", type: "string" as const },
        ],
      },
      xAxis: { label: "Product Category" },
      yAxis: { label: "Total Revenue" },
    };

    const result = getTooltips({
      formValues,
      xEncoding: {
        field: "category",
        type: "nominal",
      },
      yEncoding: {
        field: "revenue",
        type: "quantitative",
        aggregate: "sum",
      },
      colorByEncoding: { field: "region", type: "nominal" },
    });

    expect(result).toEqual([
      {
        field: "category",
        format: undefined,
        timeUnit: undefined,
        title: "Product Category",
        aggregate: undefined,
      },
      {
        field: "revenue",
        format: ",.2f",
        timeUnit: undefined,
        title: "Total Revenue",
        aggregate: "sum",
      },
      {
        field: "region",
        format: undefined,
        timeUnit: undefined,
        title: undefined,
        aggregate: undefined,
      },
      {
        field: "other",
      },
    ]);
  });

  it("should handle count aggregate with no field set", () => {
    const formValues: ChartSchemaType = {
      general: {
        xColumn: {
          field: "category",
          type: "string" as const,
          aggregate: NONE_VALUE,
        },
        yColumn: {
          field: COUNT_FIELD,
          type: "number" as const,
          aggregate: NONE_VALUE,
        },
      },
      tooltips: {
        auto: true,
        fields: [],
      },
    };

    const result = getTooltips({
      formValues,
      xEncoding: { field: "category", type: "nominal" },
      yEncoding: { aggregate: "count", type: "quantitative" },
    });

    expect(result).toEqual([
      {
        field: "category",
        format: undefined,
        timeUnit: undefined,
        title: undefined,
        aggregate: undefined,
      },
      {
        aggregate: "count",
      },
    ]);
  });

  it("should handle time unit in tooltips", () => {
    const result = getTooltips({
      formValues: {
        general: {
          xColumn: {
            field: "x",
            type: "string",
            aggregate: NONE_VALUE,
          },
          yColumn: {
            field: "y",
            type: "number",
            aggregate: NONE_VALUE,
          },
        },
        tooltips: {
          auto: true,
          fields: [],
        },
      },
      xEncoding: { field: "x", type: "nominal", timeUnit: "year" },
      yEncoding: { field: "y", type: "quantitative" },
    });

    expect(result).toEqual([
      {
        field: "x",
        bin: undefined,
        format: undefined,
        timeUnit: "year",
        title: "x", // Should be set to field name
        aggregate: undefined,
      },
      {
        field: "y",
        format: ",.2f",
        timeUnit: undefined,
        title: undefined,
        aggregate: undefined,
      },
    ]);
  });
});

describe("getColorEncoding", () => {
  it.each([
    { selectedDataType: "number", type: "quantitative", bin: { maxbins: 8 } },
    { selectedDataType: "string", type: "nominal", bin: undefined },
    { selectedDataType: "temporal", type: "temporal", bin: undefined },
  ] as const)(
    "uses heatmap color bins only for numeric encodings ($selectedDataType)",
    ({ selectedDataType, type, bin }) => {
      expect(
        getColorEncoding(ChartType.HEATMAP, {
          general: {
            colorByColumn: { field: "value", type: "number", selectedDataType },
          },
          color: { field: NONE_VALUE, bin: { maxbins: 8 } },
        }),
      ).toMatchObject({ field: "value", type, bin });
    },
  );

  it("should return undefined for pie charts", () => {
    const result = getColorEncoding(ChartType.PIE, {
      general: {
        xColumn: {
          field: "x",
          type: "string",
        },
        yColumn: {
          field: "y",
          type: "number",
        },
      },
    });

    expect(result).toBeUndefined();
  });

  it("should return undefined when no color field is set", () => {
    const result = getColorEncoding(ChartType.BAR, {
      general: {
        xColumn: {
          field: "x",
          type: "string",
        },
        yColumn: {
          field: "y",
          type: "number",
        },
      },
    });

    expect(result).toBeUndefined();
  });

  it("should return undefined when color field is NONE_VALUE", () => {
    const result = getColorEncoding(ChartType.BAR, {
      general: {
        xColumn: {
          field: "x",
          type: "string",
        },
        yColumn: {
          field: "y",
          type: "number",
        },
        colorByColumn: {
          field: NONE_VALUE,
          type: "string",
        },
      },
    });

    expect(result).toBeUndefined();
  });

  it("should return undefined when color field is empty string", () => {
    const result = getColorEncoding(ChartType.BAR, {
      general: {
        xColumn: {
          field: "x",
          type: "string",
        },
        yColumn: {
          field: "y",
          type: "number",
        },
        colorByColumn: {
          field: EMPTY_VALUE,
          type: "string",
        },
      },
    });

    expect(result).toBeUndefined();
  });

  it("should return count encoding for COUNT_FIELD", () => {
    const result = getColorEncoding(ChartType.BAR, {
      general: {
        xColumn: {
          field: "x",
          type: "string",
        },
        yColumn: {
          field: "y",
          type: "number",
        },
        colorByColumn: {
          field: COUNT_FIELD,
          type: "number",
        },
      },
    });

    expect(result).toEqual({
      aggregate: "count",
      type: "quantitative",
    });
  });

  it("should use colorByColumn when set", () => {
    const result = getColorEncoding(ChartType.BAR, {
      general: {
        xColumn: {
          field: "x",
          type: "string",
        },
        yColumn: {
          field: "y",
          type: "number",
        },
        colorByColumn: {
          field: "category",
          type: "string",
          selectedDataType: "string",
          aggregate: "count",
        },
      },
      color: {
        field: "Color",
        scheme: "category10",
      },
    });

    expect(result).toEqual({
      field: "category",
      type: "nominal",
      scale: { scheme: "category10" },
      aggregate: "count",
      bin: undefined,
    });
  });

  it("should use xColumn when color field matches xColumn field", () => {
    const result = getColorEncoding(ChartType.BAR, {
      general: {
        xColumn: {
          field: "category",
          type: "string",
          selectedDataType: "string",
        },
        yColumn: {
          field: "y",
          type: "number",
        },
      },
      color: {
        field: "X",
        scheme: "category10",
      },
    });

    expect(result).toEqual({
      field: "category",
      type: "nominal",
      scale: { scheme: "category10" },
      aggregate: undefined,
      bin: undefined,
    });
  });

  it("should use yColumn when color field matches yColumn field", () => {
    const result = getColorEncoding(ChartType.BAR, {
      general: {
        xColumn: {
          field: "x",
          type: "string",
        },
        yColumn: {
          field: "value",
          type: "number",
          selectedDataType: "number",
          aggregate: "sum",
        },
      },
      color: {
        field: "Y",
        scheme: "viridis",
      },
    });

    expect(result).toEqual({
      field: "value",
      type: "quantitative",
      scale: { scheme: "viridis" },
      aggregate: "sum",
      bin: undefined,
    });
  });

  it("should return undefined when color field doesn't match any column", () => {
    const result = getColorEncoding(ChartType.BAR, {
      general: {
        xColumn: {
          field: "x",
          type: "string",
        },
        yColumn: {
          field: "y",
          type: "number",
        },
      },
      color: {
        field: "Color",
        scheme: "category10",
      },
    });

    expect(result).toBeUndefined();
  });

  it("should handle bin encoding for numeric data", () => {
    const result = getColorEncoding(ChartType.HEATMAP, {
      general: {
        xColumn: {
          field: "x",
          type: "string",
        },
        yColumn: {
          field: "y",
          type: "number",
        },
        colorByColumn: {
          field: "value",
          type: "number",
          selectedDataType: "number",
        },
      },
      color: {
        field: NONE_VALUE,
        bin: { maxbins: 10 },
      },
    });

    expect(result).toEqual({
      field: "value",
      type: "quantitative",
      scale: undefined,
      aggregate: undefined,
      bin: { maxbins: 10 },
    });
  });

  it("should handle color range instead of scheme", () => {
    const result = getColorEncoding(ChartType.BAR, {
      general: {
        xColumn: {
          field: "x",
          type: "string",
        },
        yColumn: {
          field: "y",
          type: "number",
        },
        colorByColumn: {
          field: "category",
          type: "string",
          selectedDataType: "string",
        },
      },
      color: {
        field: NONE_VALUE,
        range: ["red", "blue", "green"],
      },
    });

    expect(result).toEqual({
      field: "category",
      type: "nominal",
      scale: { range: ["red", "blue", "green"] },
      aggregate: undefined,
      bin: undefined,
    });
  });

  it("should handle temporal data types", () => {
    const result = getColorEncoding(ChartType.BAR, {
      general: {
        xColumn: {
          field: "x",
          type: "string",
        },
        yColumn: {
          field: "y",
          type: "number",
        },
        colorByColumn: {
          field: "date",
          type: "datetime",
          selectedDataType: "temporal",
          aggregate: "sum",
        },
      },
    });

    expect(result).toEqual({
      field: "date",
      type: "temporal",
      scale: undefined,
      aggregate: undefined, // temporal data types don't support aggregation
      bin: undefined,
    });
  });

  it("should handle string aggregation functions", () => {
    const result = getColorEncoding(ChartType.BAR, {
      general: {
        xColumn: {
          field: "x",
          type: "string",
        },
        yColumn: {
          field: "y",
          type: "number",
        },
        colorByColumn: {
          field: "category",
          type: "string",
          selectedDataType: "string",
          aggregate: "count",
        },
      },
    });

    expect(result).toEqual({
      field: "category",
      type: "nominal",
      scale: undefined,
      aggregate: "count",
      bin: undefined,
    });
  });

  it("should return undefined for invalid string aggregation", () => {
    const result = getColorEncoding(ChartType.BAR, {
      general: {
        xColumn: {
          field: "x",
          type: "string",
        },
        yColumn: {
          field: "y",
          type: "number",
        },
        colorByColumn: {
          field: "category",
          type: "string",
          selectedDataType: "string",
          aggregate: "sum", // sum is not valid for string
        },
      },
    });

    expect(result).toEqual({
      field: "category",
      type: "nominal",
      scale: undefined,
      aggregate: undefined, // sum is not valid for strings
      bin: undefined,
    });
  });
});

describe("getAggregate", () => {
  it("should return undefined for temporal data types", () => {
    const result = getAggregate("sum", "temporal");
    expect(result).toBeUndefined();
  });

  it("should return undefined for NONE_VALUE", () => {
    const result = getAggregate(NONE_VALUE, "number");
    expect(result).toBeUndefined();
  });

  it("should return undefined for BIN_AGGREGATION", () => {
    const result = getAggregate("bin", "number");
    expect(result).toBeUndefined();
  });

  it("should return defaultAggregate when aggregate is undefined", () => {
    const result = getAggregate(undefined, "number", "mean");
    expect(result).toEqual("mean");
  });

  it("should return undefined when aggregate is undefined and no default", () => {
    const result = getAggregate(undefined, "number");
    expect(result).toBeUndefined();
  });

  it("should return valid string aggregation for string data types", () => {
    const result = getAggregate("count", "string");
    expect(result).toEqual("count");
  });

  it("should return undefined for invalid string aggregation", () => {
    const result = getAggregate("sum", "string");
    expect(result).toBeUndefined();
  });

  it("should return aggregate for numeric data types", () => {
    const result = getAggregate("sum", "number");
    expect(result).toEqual("sum");
  });
});

describe("getBinEncoding", () => {
  it("should return maxbins for HEATMAP chart type", () => {
    const result = getBinEncoding(ChartType.HEATMAP, "number", {
      binned: false,
      maxbins: 10,
    });
    expect(result).toEqual({ maxbins: 10 });
  });

  it("should return undefined for HEATMAP without maxbins", () => {
    const result = getBinEncoding(ChartType.HEATMAP, "number", {
      binned: false,
    });
    expect(result).toBeUndefined();
  });

  it("should return undefined when not binned", () => {
    const result = getBinEncoding(ChartType.BAR, "number", {
      binned: false,
      step: 5,
    });
    expect(result).toBeUndefined();
  });

  it("should return undefined for non-numeric data types", () => {
    const result = getBinEncoding(ChartType.BAR, "string", {
      binned: true,
      step: 5,
    });
    expect(result).toBeUndefined();
  });

  it("should return true when binned with no parameters", () => {
    const result = getBinEncoding(ChartType.BAR, "number", {
      binned: true,
    });
    expect(result).toBe(true);
  });

  it("should return step parameter when provided", () => {
    const result = getBinEncoding(ChartType.BAR, "number", {
      binned: true,
      step: 5,
    });
    expect(result).toEqual({ step: 5 });
  });

  it("should return maxbins parameter when provided", () => {
    const result = getBinEncoding(ChartType.BAR, "number", {
      binned: true,
      maxbins: 20,
    });
    expect(result).toEqual({ maxbins: 20 });
  });

  it("should return both step and maxbins when both provided", () => {
    const result = getBinEncoding(ChartType.BAR, "number", {
      binned: true,
      step: 5,
      maxbins: 20,
    });
    expect(result).toEqual({ step: 5, maxbins: 20 });
  });

  it("should return undefined when binValues is undefined", () => {
    const result = getBinEncoding(ChartType.BAR, "number");
    expect(result).toBeUndefined();
  });

  it("should return defaultBinValues when binValues is undefined", () => {
    const result = getBinEncoding(ChartType.BAR, "number", undefined, {
      step: 10,
    });
    expect(result).toEqual({ step: 10 });
  });

  it("should handle zero values for step and maxbins", () => {
    const result = getBinEncoding(ChartType.BAR, "number", {
      binned: true,
      step: 0,
      maxbins: 0,
    });
    expect(result).toEqual({ step: 0, maxbins: 0 });
  });

  it("should work with different chart types", () => {
    const chartTypes = [ChartType.BAR, ChartType.LINE, ChartType.SCATTER];

    for (const chartType of chartTypes) {
      const result = getBinEncoding(chartType, "number", {
        binned: true,
        step: 10,
      });
      expect(result).toEqual({ step: 10 });
    }
  });
});

describe("Special character escaping in specs", () => {
  it("should escape dots in field names", () => {
    const result = getAxisEncoding(
      {
        field: "value.data",
        selectedDataType: "number",
        aggregate: "sum",
        timeUnit: undefined,
      },
      {
        binValues: undefined,
        label: "Value",
        stack: false,
        chartType: ChartType.BAR,
      },
    );

    invariant("field" in result, "field should be defined");
    expect(result.field).toBe("value\\.data");
  });

  it("should escape brackets in field names", () => {
    const result = getAxisEncoding(
      {
        field: "data[0]",
        selectedDataType: "number",
        aggregate: "mean",
        timeUnit: undefined,
      },
      {
        binValues: undefined,
        label: "Data",
        stack: false,
        chartType: ChartType.BAR,
      },
    );

    invariant("field" in result, "field should be defined");
    expect(result.field).toBe("data\\[0\\]");
  });

  it("should escape colons in field names", () => {
    const result = getAxisEncoding(
      {
        field: "time:stamp",
        selectedDataType: "temporal",
        aggregate: NONE_VALUE,
        timeUnit: "yearmonth",
      },
      {
        binValues: undefined,
        label: "Timestamp",
        stack: false,
        chartType: ChartType.LINE,
      },
    );

    invariant("field" in result, "field should be defined");
    expect(result.field).toBe("time\\:stamp");
  });

  it("should escape multiple special characters in field names", () => {
    const result = getAxisEncoding(
      {
        field: "data[0].value:result",
        selectedDataType: "number",
        aggregate: "sum",
        timeUnit: undefined,
      },
      {
        binValues: undefined,
        label: "Result",
        stack: false,
        chartType: ChartType.BAR,
      },
    );

    invariant("field" in result, "field should be defined");
    expect(result.field).toBe("data\\[0\\]\\.value\\:result");
  });

  it("should escape special characters in color encoding", () => {
    const formValues: ChartSchemaType = {
      general: {
        colorByColumn: {
          field: "group.name",
          selectedDataType: "string",
          aggregate: NONE_VALUE,
        },
      },
    };

    const result = getColorEncoding(ChartType.BAR, formValues);

    invariant(result && "field" in result, "field should be defined");
    expect(result?.field).toBe("group\\.name");
  });

  it("should escape special characters in tooltip field names", () => {
    const formValues: ChartSchemaType = {
      general: {
        xColumn: {
          field: "category",
          selectedDataType: "string",
          aggregate: NONE_VALUE,
        },
        yColumn: {
          field: "value.data",
          selectedDataType: "number",
          aggregate: "sum",
        },
      },
      tooltips: {
        auto: true,
        fields: [],
      },
    };

    const xEncoding: PositionDef<string> = {
      field: "category\\.escaped",
      type: "nominal",
    };

    const yEncoding: PositionDef<string> = {
      field: "value\\.data",
      type: "quantitative",
      aggregate: "sum",
    };

    const result = getTooltips({
      formValues,
      xEncoding,
      yEncoding,
    });

    expect(result).toBeDefined();
    expect(result?.[0]?.field).toBe("category\\.escaped");
    expect(result?.[1]?.field).toBe("value\\.data");
  });
});
