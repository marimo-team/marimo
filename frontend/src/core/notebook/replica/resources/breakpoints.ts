/* Copyright 2026 Marimo. All rights reserved. */

import type { NotebookResource } from "@marimo-team/client";
import type { BreakpointsOutput } from "@marimo-team/client/protocol";

export const breakpoints: NotebookResource<
  BreakpointsOutput | null,
  "marimo.breakpoints"
> = {
  initial: null,
  on: {
    "marimo.breakpoints": (_, { data }) => data["marimo.breakpoints"],
  },
};
