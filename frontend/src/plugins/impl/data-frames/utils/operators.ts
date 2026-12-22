/* Copyright 2026 Marimo. All rights reserved. */
import { z } from "zod";
import type { DataType } from "@/core/kernel/messages";
import { FieldOptions } from "../../../../components/forms/options";

const Schema = {
  decimal: z
    .string()
    .trim()
    .regex(/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/)
    .describe(FieldOptions.of({ label: "Value" })),
  number: z.coerce.number().describe(FieldOptions.of({ label: "Value" })),
  string: z
    .string()
    .min(1)
    .describe(FieldOptions.of({ label: "Value" })),
  stringColumnValues: z
    .string()
    .min(1)
    .describe(FieldOptions.of({ label: "Value", special: "column_values" })),
  stringMultiColumnValues: z
    .array(z.string())
    .min(1)
    .describe(FieldOptions.of({ label: "Value", special: "column_values" })),
  date: z.coerce
    .date()
    .describe(FieldOptions.of({ label: "Value", special: "date" })),
  datetime: z.coerce
    .date()
    .describe(FieldOptions.of({ label: "Value", special: "datetime" })),
  time: z
    .string()
    .regex(/^\d{2}:\d{2}(:\d{2})?$/)
    .describe(FieldOptions.of({ label: "Value", special: "time" })),
};

export const BOOLEAN_OPERATORS = {
  is_true: [],
  is_false: [],
};

const createComparisonOperators = (schema: z.ZodType) => ({
  "==": [schema],
  "!=": [schema],
  ">": [schema],
  ">=": [schema],
  "<": [schema],
  "<=": [schema],
  between: [z.object({ min: schema, max: schema })],
  is_null: [],
  is_not_null: [],
});

export const NUMERIC_OPERATORS = createComparisonOperators(Schema.number);
const decimalValues = z
  .array(Schema.decimal.nullable())
  .min(1)
  .describe(FieldOptions.of({ label: "Value", special: "column_values" }));
const DECIMAL_OPERATORS = {
  ...createComparisonOperators(Schema.decimal),
  in: [decimalValues],
  not_in: [decimalValues],
};
export const DATE_OPERATORS = createComparisonOperators(Schema.date);
export const TIME_OPERATORS = createComparisonOperators(Schema.time);
export const DATETIME_OPERATORS = createComparisonOperators(Schema.datetime);

export const STRING_OPERATORS = {
  equals: [Schema.stringColumnValues],
  does_not_equal: [Schema.stringColumnValues],
  contains: [Schema.string],
  regex: [Schema.string],
  starts_with: [Schema.string],
  ends_with: [Schema.string],
  in: [Schema.stringMultiColumnValues],
  not_in: [Schema.stringMultiColumnValues],
  is_empty: [],
  is_null: [],
  is_not_null: [],
};

export const ALL_OPERATORS = {
  ...BOOLEAN_OPERATORS,
  ...NUMERIC_OPERATORS,
  ...DATE_OPERATORS,
  ...TIME_OPERATORS,
  ...DATETIME_OPERATORS,
  ...STRING_OPERATORS,
};

export type OperatorType = keyof typeof ALL_OPERATORS;

function numpyTypeToDataType(
  type: string,
): Exclude<DataType, "geometry"> | "decimal" {
  if (!type) {
    return "unknown";
  }

  if (type.startsWith("int")) {
    return "integer";
  }

  if (type === "decimal") {
    return "decimal";
  }

  if (
    type.startsWith("float") ||
    type.startsWith("uint") ||
    type.startsWith("number") ||
    type.startsWith("complex")
  ) {
    return "number";
  }

  if (
    type.startsWith("string") ||
    type.startsWith("object") ||
    type.startsWith("utf8")
  ) {
    return "string";
  }

  if (type.startsWith("datetime")) {
    return "datetime";
  }

  if (type.startsWith("time")) {
    return "time";
  }

  if (type.startsWith("date")) {
    return "date";
  }

  if (type.startsWith("bool")) {
    return "boolean";
  }

  return "unknown";
}

const operatorsByDtype = {
  decimal: DECIMAL_OPERATORS,
  integer: NUMERIC_OPERATORS,
  number: NUMERIC_OPERATORS,
  string: STRING_OPERATORS,
  date: DATE_OPERATORS,
  datetime: DATETIME_OPERATORS,
  time: TIME_OPERATORS,
  boolean: BOOLEAN_OPERATORS,
  unknown: {},
};

export function getOperatorForDtype(
  dtype: string | undefined,
): readonly string[] {
  return dtype ? Object.keys(operatorsByDtype[numpyTypeToDataType(dtype)]) : [];
}

export function getSchemaForOperator(
  dtype: string | undefined,
  operator: string,
): [z.ZodType] | [] {
  if (!dtype || !operator) {
    return [];
  }

  return safeGet(operatorsByDtype[numpyTypeToDataType(dtype)], operator);
}

export function isConditionValueValid(operator: string, value: unknown) {
  const possibleSchemas = [
    safeGet(BOOLEAN_OPERATORS, operator),
    safeGet(DATE_OPERATORS, operator),
    safeGet(TIME_OPERATORS, operator),
    safeGet(DATETIME_OPERATORS, operator),
    safeGet(NUMERIC_OPERATORS, operator),
    safeGet(STRING_OPERATORS, operator),
  ].flat();

  if (possibleSchemas.length === 0) {
    return true;
  }
  return possibleSchemas.some((schema) => schema.safeParse(value).success);
}

const safeGet = (
  obj: Record<string, z.ZodType[]>,
  key: string,
): [z.ZodType] | [] => {
  const schema = obj[key]?.[0];
  return schema ? [schema] : [];
};
