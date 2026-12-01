/* Copyright 2026 Marimo. All rights reserved. */

import { Schema } from "effect";
import { HttpApiEndpoint, OpenApi } from "effect/http-api";
import * as P from "../api/Parameters.ts";
import { defineNotebookExtension } from "../marimo/defineNotebookExtension.ts";
import * as Problems from "../Problems.ts";

const record = Schema.Struct({ tags: Schema.Array(Schema.String) }).annotate({
  identifier: "NotebookTags",
});
const common = {
  params: P.notebook,
  headers: P.idempotent,
  success: record,
  error: Problems.Mutation.members,
};
const replace = HttpApiEndpoint.put("replaceTags", "/", {
  ...common,
  payload: record,
})
  .annotate(OpenApi.Identifier, "notebook.extensions.tags.replace")
  .annotate(OpenApi.Summary, "Replace the notebook tags");
const clear = HttpApiEndpoint.post("clearTags", "/clear", common)
  .annotate(OpenApi.Identifier, "notebook.extensions.tags.clear")
  .annotate(OpenApi.Summary, "Clear the notebook tags");
export const notebookTags = defineNotebookExtension({
  name: "marimo.tags",
  record,
  endpoints: [replace, clear],
});
