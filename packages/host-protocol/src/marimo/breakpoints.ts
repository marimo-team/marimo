/* Copyright 2026 Marimo. All rights reserved. */

import { Schema } from "effect";
import { HttpApiEndpoint, OpenApi } from "effect/http-api";
import * as P from "../api/Parameters.ts";
import { Integer } from "../internal/schema.ts";
import { CellId } from "../model/Ids.ts";
import * as Problems from "../Problems.ts";
import { defineHostExtension } from "./defineHostExtension.ts";

const BreakpointLine = Integer.check(Schema.isGreaterThanOrEqualTo(1)).annotate(
  { identifier: "BreakpointLine" },
);

const cells = Schema.Record(CellId, Schema.Array(BreakpointLine)).annotateKey({
  description: "One-based breakpoint lines by cell id.",
});

const ReplaceBreakpointsRequest = Schema.Struct({ cells }).annotate({
  identifier: "ReplaceBreakpointsRequest",
});
const Breakpoints = Schema.Struct({ cells }).annotate({
  identifier: "Breakpoints",
  description:
    "The loaded notebook's breakpoint set. Each runtime starts with the notebook's current set.",
});

const Replace = HttpApiEndpoint.put("replaceBreakpoints", "/", {
  params: P.notebook,
  headers: P.idempotent,
  payload: ReplaceBreakpointsRequest,
  success: Breakpoints,
  error: Problems.Mutation.members,
})
  .annotate(OpenApi.Identifier, "notebook.extensions.breakpoints.replace")
  .annotate(OpenApi.Summary, "Replace the notebook's debugger breakpoints")
  .annotate(
    OpenApi.Description,
    "An empty cells object clears all breakpoints. The host accepts changes even without a live runtime and publishes the set on the notebook stream.",
  );

export default defineHostExtension({
  name: "marimo.breakpoints",
  modes: ["edit"],
  record: Breakpoints,
  endpoints: [Replace],
});
