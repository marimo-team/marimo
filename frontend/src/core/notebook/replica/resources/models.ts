/* Copyright 2026 Marimo. All rights reserved. */

import type { NotebookResource } from "@marimo-team/client";
import type { Model, ModelId } from "@marimo-team/client/protocol";

export type Models = ReadonlyMap<ModelId, Model>;

export const models: NotebookResource<Models, "model"> = {
  initial: new Map(),
  on: {
    model: (state, { data: { model } }) => new Map(state).set(model.id, model),
    "model.patched": (state, { data: { patch } }) => {
      const model = state.get(patch.id);
      if (!model) {
        return state;
      }
      return new Map(state).set(model.id, {
        ...model,
        state: { ...model.state, ...patch.state },
      });
    },
    "model.removed": (state, { data: { id } }) => {
      if (!state.has(id)) {
        return state;
      }
      const next = new Map(state);
      next.delete(id);
      return next;
    },
  },
};
