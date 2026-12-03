/* Copyright 2026 Marimo. All rights reserved. */

import type { NotebookResource } from "@marimo-team/client";
import type { DiscoveredDataSourcesOutput } from "@marimo-team/client/protocol";

export const dataSources: NotebookResource<
  DiscoveredDataSourcesOutput | null,
  "marimo.data_sources"
> = {
  initial: null,
  on: {
    "marimo.data_sources": (_, { data }) => data["marimo.data_sources"],
  },
};
