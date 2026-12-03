/* Copyright 2026 Marimo. All rights reserved. */

import { Schema } from "effect";
import { HttpApiEndpoint, HttpApiError, OpenApi } from "effect/http-api";
import * as P from "../api/Parameters.ts";
import { defineHostExtension } from "../marimo/defineHostExtension.ts";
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
class StaleTagsProblem extends HttpApiError.Problem<StaleTagsProblem>()(
  "StaleTagsProblem",
  { type: "urn:marimo:problem:stale-tags", status: 412, title: "Tags changed" },
  {},
) {}

const clear = HttpApiEndpoint.post("clearTags", "/:tag_set/clear", {
  ...common,
  params: Schema.Struct({
    notebook_id: P.NotebookId,
    tag_set: Schema.String.annotate({ identifier: "TagSetId" }),
  }),
  headers: Schema.Struct({
    "idempotency-key": P.IdempotencyKey,
    "tag-revision": Schema.String.annotate({ identifier: "TagRevision" }),
  }),
  error: [...Problems.Mutation.members, StaleTagsProblem],
})
  .annotate(OpenApi.Identifier, "notebook.extensions.tags.clear")
  .annotate(OpenApi.Summary, "Clear the notebook tags");
export const notebookTags = defineHostExtension({
  name: "marimo.tags",
  modes: ["edit", "run"],
  record,
  endpoints: [replace, clear],
});
