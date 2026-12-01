/* Copyright 2026 Marimo. All rights reserved. */

import type { NotebookResource } from "@marimo-team/client";
import type { BreakpointsOutput } from "@marimo-team/client/protocol";

export const breakpoints: NotebookResource<
  BreakpointsOutput | null,
  "marimo.breakpoints" | "runtime"
> = {
  initial: null,
  on: {
    "marimo.breakpoints": (_, { data }) => data["marimo.breakpoints"],
    runtime: (state, { data: { runtime } }) =>
      runtime.id === state?.runtime_id && runtime.state.status !== "ended"
        ? state
        : null,
    "runtime.removed": (state, { data }) =>
      data.id === state?.runtime_id ? null : state,
  },
};
