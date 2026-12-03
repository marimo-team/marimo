/* Copyright 2026 Marimo. All rights reserved. */

import type { NotebookResource } from "@marimo-team/client";
import type { DiscoveredDataSourcesOutput } from "@marimo-team/client/protocol";

export const dataSources: NotebookResource<
  DiscoveredDataSourcesOutput | null,
  "marimo.data_sources" | "runtime"
> = {
  initial: null,
  on: {
    "marimo.data_sources": (_, { data }) => data["marimo.data_sources"],
    runtime: (state, { data: { runtime } }) =>
      runtime.id === state?.runtime_id && runtime.state.status !== "ended"
        ? state
        : null,
    "runtime.removed": (state, { data }) =>
      data.id === state?.runtime_id ? null : state,
  },
};
