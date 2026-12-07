/* Copyright 2026 Marimo. All rights reserved. */
import type { NotebookResource } from "@marimo-team/client";
import type { ModelOutput } from "@marimo-team/client/protocol";

export type Models = ReadonlyMap<string, ModelOutput>;

export const models: NotebookResource<Models, "model"> = {
  initial: new Map(),
  on: {
    model: (records, { data: { model } }) =>
      new Map(records).set(model.id, model),
    "model.removed": (records, { data: { id } }) => {
      if (!records.has(id)) {
        return records;
      }
      const next = new Map(records);
      next.delete(id);
      return next;
    },
  },
};
