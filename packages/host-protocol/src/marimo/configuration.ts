/* Copyright 2026 Marimo. All rights reserved. */

import { Schema } from "effect";
import { HttpApiEndpoint, OpenApi } from "effect/http-api";
import * as P from "../api/Parameters.ts";
import { defineHostExtension } from "./defineHostExtension.ts";
import { JsonValue } from "../model/Events.ts";
import * as Problems from "../Problems.ts";

const Values = Schema.Record(Schema.String, JsonValue);
const Source = Schema.Struct({
  id: Schema.String,
  label: Schema.String,
  writable: Schema.Boolean,
}).annotate({ identifier: "ConfigurationSource" });
const Origin = Schema.Struct({
  path: Schema.Array(Schema.String),
  source_id: Schema.String,
}).annotate({ identifier: "ConfigurationOrigin" });

export const Configuration = Schema.Struct({
  effective_config: Values,
  source_values: Schema.Record(Schema.String, Values),
  sources: Schema.Array(Source),
  provenance: Schema.Array(Origin),
}).annotate({ identifier: "Configuration" });

const Change = Schema.Struct({
  path: Schema.Array(Schema.String),
  value: Schema.optionalKey(JsonValue),
  // Pyodide's msgspec cannot decode boolean literals; the handler requires true.
  unset: Schema.optionalKey(Schema.Boolean),
}).annotate({ identifier: "ConfigurationChange" });
const Update = Schema.Struct({
  source_id: Schema.String,
  changes: Schema.Array(Change),
}).annotate({ identifier: "SetConfigurationRequest" });
const Set = HttpApiEndpoint.patch("setConfiguration", "/", {
  params: P.notebook,
  headers: P.idempotent,
  payload: Update,
  success: Configuration,
  error: Problems.Mutation.members,
})
  .annotate(OpenApi.Identifier, "notebook.extensions.configuration.set")
  .annotate(OpenApi.Summary, "Set configuration values");

export default defineHostExtension({
  name: "marimo.configuration",
  record: Configuration,
  endpoints: [Set],
});
