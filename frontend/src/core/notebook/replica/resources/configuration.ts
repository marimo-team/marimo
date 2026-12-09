/* Copyright 2026 Marimo. All rights reserved. */

import type { NotebookResource } from "@marimo-team/client";
import type { ConfigurationOutput } from "@marimo-team/client/protocol";

export const configuration: NotebookResource<
  ConfigurationOutput | null,
  "marimo.configuration"
> = {
  initial: null,
  on: {
    "marimo.configuration": (_, { data }) => data["marimo.configuration"],
  },
};
