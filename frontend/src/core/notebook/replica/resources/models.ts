/* Copyright 2026 Marimo. All rights reserved. */

import type { NotebookResource } from "@marimo-team/client";
import type { Model, ModelId, ModelPatch } from "@marimo-team/client/protocol";

interface ModelRecord extends Model {
  readonly requestId?: string;
}

export type Models = ReadonlyMap<ModelId, ModelRecord>;

function applyPatch(model: Model, patch: ModelPatch): Model {
  if (!model.buffer_paths && !patch.buffer_paths) {
    return { ...model, state: { ...model.state, ...patch.state } };
  }

  // A binary field may have no JSON entry. A replacement drops its whole subtree.
  const roots = new Set(Object.keys(patch.state));
  for (const [root] of patch.buffer_paths ?? []) {
    if (typeof root === "string") {
      roots.add(root);
    }
  }
  const { buffers = [], buffer_paths = [], ...rest } = model;
  const retained = Object.entries(model.state).filter(
    ([key]) => !roots.has(key),
  );
  const state = { ...Object.fromEntries(retained), ...patch.state };
  const paths: NonNullable<Model["buffer_paths"]> = [];
  const data: NonNullable<Model["buffers"]> = [];
  for (const [index, path] of buffer_paths.entries()) {
    const root = path[0];
    if (typeof root === "string" && !roots.has(root)) {
      paths.push(path);
      data.push(buffers[index]);
    }
  }
  if (!paths.length && !patch.buffer_paths?.length) {
    return { ...rest, state };
  }
  return {
    ...rest,
    state,
    buffer_paths: [...paths, ...(patch.buffer_paths ?? [])],
    buffers: [...data, ...(patch.buffers ?? [])],
  };
}

export const models: NotebookResource<Models, "model"> = {
  initial: new Map(),
  on: {
    model: (state, { data: { model } }) => new Map(state).set(model.id, model),
    "model.patched": (state, { data: { patch, request_id } }) => {
      const model = state.get(patch.id);
      if (!model) {
        return state;
      }
      return new Map(state).set(model.id, {
        ...applyPatch(model, patch),
        requestId: request_id,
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
