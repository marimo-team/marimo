/* Copyright 2026 Marimo. All rights reserved. */

import { z } from "zod";
import { DATA_TYPES } from "@/core/kernel/messages";
import { TransformationsSchema } from "../impl/data-frames/schema";
import type { PluginOpenAPIDocument } from "./plugin-schema";

const components =
  "../../../../../frontend/plugins.openapi.yaml#/components/schemas/";
const ref = ($ref: string) => ({ $ref });
const object = { type: "object" };
const array = { type: "array" } as const;
const number = { type: "number" };
const string = { type: "string" };
const integer = { type: "integer" };
const pair = { ...array, items: number, minItems: 2, maxItems: 2 };

function fields(
  required: Record<string, unknown>,
  optional: Record<string, unknown> = {},
) {
  return {
    ...object,
    required: Object.keys(required),
    properties: { ...required, ...optional },
  };
}

const fileList = "marimo-file-browser.list_directory.output/properties/files";
const group = "marimo-dataframe.search.input/properties/filters";
const positionalEdit =
  "marimo-data-editor.data/properties/initialValue/properties/edits/items";

function dataframeValue() {
  // Form defaults include random seeds. Only the wire shape belongs here.
  return z.toJSONSchema(TransformationsSchema, {
    io: "input",
    override({ jsonSchema, path }) {
      delete jsonSchema.default;
      delete jsonSchema.description;
      if (path.at(-1) === "where" && jsonSchema.type === "array") {
        // Submitting the form can filter out every incomplete condition.
        jsonSchema.anyOf = [
          { ...array, items: jsonSchema.items },
          ref(components + group),
        ];
        delete jsonSchema.type;
        delete jsonSchema.items;
        delete jsonSchema.minItems;
      }
    },
  });
}

const wireValues: Record<string, object> = {
  altair_chart: {
    ...object,
    additionalProperties: {
      ...object,
      additionalProperties: { anyOf: [array, fields({ or: array })] },
    },
  },
  array: { ...object, propertyNames: { pattern: "^(0|[1-9][0-9]*)$" } },
  button: { ...integer, minimum: 0 },
  data_editor: fields({
    edits: {
      ...array,
      items: {
        anyOf: [
          ref(components + positionalEdit),
          fields({ rowIdx: integer, type: { const: "remove" } }),
          fields({ columnIdx: integer, type: { const: "remove" } }),
          fields({
            columnIdx: integer,
            newName: string,
            type: { const: "rename" },
          }),
          fields(
            { columnIdx: integer, newName: string, type: { const: "insert" } },
            { dataType: { enum: DATA_TYPES } },
          ),
        ],
      },
    },
  }),
  data_explorer: fields({
    mark: { type: ["string", "object"] },
    encoding: {
      ...object,
      additionalProperties: fields({ field: { type: ["string", "object"] } }),
    },
    config: object,
  }),
  dataframe: dataframeValue(),
  dictionary: object,
  file: {
    ...array,
    items: {
      ...array,
      prefixItems: [string, { ...string, contentEncoding: "base64" }],
      minItems: 2,
      maxItems: 2,
    },
  },
  file_browser: ref(components + fileList),
  form: {},
  matplotlib: {
    anyOf: [
      { ...object, maxProperties: 0 },
      fields({ has_selection: { const: false } }),
      fields({
        has_selection: { const: true },
        type: { const: "box" },
        data: fields({
          x_min: number,
          x_max: number,
          y_min: number,
          y_max: number,
        }),
      }),
      fields({
        has_selection: { const: true },
        type: { const: "lasso" },
        data: { ...array, items: pair },
      }),
    ],
  },
  microphone: { ...string, contentEncoding: "base64" },
  panel: { ...object, maxProperties: 0 },
  plotly: {
    ...object,
    properties: {
      indices: { ...array, items: integer },
      points: { ...array, items: object },
      range: { ...object, properties: { x: array, y: array } },
      lasso: { ...object, properties: { x: array, y: array } },
      xaxis: object,
      yaxis: object,
      selections: { ...array, items: object },
      dragmode: { anyOf: [string, { const: false }] },
    },
  },
  refresh: string,
  tabs: { ...string, pattern: "^(|0|[1-9][0-9]*)$" },
};

const existing = ["slider", "table", "chat", "anywidget"];
const aliases = {
  batch: "dictionary",
  experimental_data_editor: "data_editor",
  run_button: "button",
};
const tags: Record<string, string> = {
  altair_chart: "vega",
  array: "dict",
  dictionary: "dict",
  chat: "chatbot",
};

export function buildModelContracts(document: PluginOpenAPIDocument) {
  const schemas = document.components.schemas;
  const definitions: Record<string, unknown> = {};
  const contracts = [
    ...existing,
    ...Object.keys(wireValues),
    "checkbox",
    "code_editor",
    "date",
    "date_range",
    "datetime",
    "dropdown",
    "matrix",
    "multiselect",
    "number",
    "radio",
    "range_slider",
    "switch",
    "text",
    "text_area",
  ].toSorted();
  for (const name of contracts) {
    const tag = tags[name] ?? name.replaceAll("_", "-");
    const prefix = `marimo-${tag}.`;
    const dataName = `${prefix}data`;
    if (!schemas[dataName]) {
      throw new Error(`Missing plugin schema for ${name}`);
    }
    const functions = Object.fromEntries(
      Object.keys(schemas)
        .filter((key) => key.startsWith(prefix) && key.endsWith(".input"))
        .map((key) => {
          const func = key.slice(prefix.length, -".input".length);
          return [
            func,
            {
              input: ref(components + key),
              output: ref(`${components}${prefix}${func}.output`),
            },
          ];
        }),
    );
    const metadata = { "x-rpc": functions };
    if (existing.includes(name)) {
      definitions[name] = { ...ref(`${name}.v1.json`), ...metadata };
      continue;
    }
    const value =
      wireValues[name] ??
      ref(`${components}${dataName}/properties/initialValue`);
    definitions[name] = {
      ...ref("#/$defs/model"),
      properties: {
        contract: { const: `marimo.ui.${name}.v1` },
        state: fields({ value }),
      },
      ...metadata,
    };
  }
  for (const [name, target] of Object.entries(aliases)) {
    definitions[name] = ref(`#/$defs/${target}`);
  }
  return {
    $schema: "https://json-schema.org/draft/2020-12/schema",
    title: "Public mo.ui models",
    oneOf: contracts.map((name) => ref(`#/$defs/${name}`)),
    $defs: {
      model: fields({
        id: { ...string, minLength: 1 },
        contract: string,
        config: object,
        state: object,
      }),
      ...definitions,
    },
  };
}
