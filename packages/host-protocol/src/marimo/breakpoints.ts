/* Copyright 2026 Marimo. All rights reserved. */

import { Schema } from "effect";
import { HttpApiEndpoint, OpenApi } from "effect/http-api";
import * as P from "../api/Parameters.ts";
import { Integer } from "../internal/schema.ts";
import { CellId, RuntimeId } from "../model/Ids.ts";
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
const Breakpoints = Schema.Struct({ runtime_id: RuntimeId, cells }).annotate({
  identifier: "Breakpoints",
  description:
    "The breakpoint set requested for the live runtime. Reconnecting restores the set. A replacement runtime starts with an empty set.",
});

const Replace = HttpApiEndpoint.put("replaceBreakpoints", "/", {
  params: P.notebook,
  headers: P.idempotent,
  payload: ReplaceBreakpointsRequest,
  success: Breakpoints,
  error: [...Problems.Mutation.members, Problems.NoRuntimeProblem],
})
  .annotate(OpenApi.Identifier, "notebook.extensions.breakpoints.replace")
  .annotate(
    OpenApi.Summary,
    "Replace the current runtime's debugger breakpoints",
  )
  .annotate(
    OpenApi.Description,
    "An empty cells object clears all breakpoints. The host publishes the accepted set on the notebook stream. A notebook without a live runtime answers no-runtime.",
  );

export default defineHostExtension({
  name: "marimo.breakpoints",
  record: Breakpoints,
  endpoints: [Replace],
});
