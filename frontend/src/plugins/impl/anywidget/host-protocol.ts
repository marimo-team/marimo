/* Copyright 2026 Marimo. All rights reserved. */

import { idempotencyKey } from "@marimo-team/client";
import { JsonValue, type ModelOutput } from "@marimo-team/client/protocol";
import type { createStore } from "jotai/vanilla";
import { isEqual } from "lodash-es";
import { z } from "zod";
import type { NotebookReplica } from "@/core/notebook/replica";
import {
  type Base64String,
  base64ToDataView,
  dataViewToBase64,
} from "@/utils/json/base64";
import { Logger } from "@/utils/Logger";
import { Semaphore } from "@/utils/semaphore";
import { getMarimoInternal, Model } from "./model";
import type { WidgetRegistry } from "./registry";
import { decodeFromWire, serializeBuffersToBase64 } from "./serialization";
import { isWidgetModelId, type ModelState, type WidgetModelId } from "./types";

const Spec = z.object({ url: z.string(), hash: z.string() });
const State = z.looseObject({
  buffers: z.array(z.string()).default([]),
  buffer_paths: z.array(z.array(z.union([z.string(), z.number()]))).default([]),
});

interface Draft {
  patch: ModelState;
}

interface Entry {
  record: ModelOutput;
  confirmed: ModelState;
  pending: Map<string, Draft>;
  commands: AbortController;
}

export function connectHostWidgets({
  store,
  replica,
  registry,
  signal,
}: {
  store: ReturnType<typeof createStore>;
  replica: NotebookReplica;
  registry: WidgetRegistry;
  signal: AbortSignal;
}) {
  const entries = new Map<WidgetModelId, Entry>();

  function refresh(
    id: WidgetModelId,
    entry: Entry,
    keys: Iterable<string>,
    preserveUnsaved = false,
  ) {
    const model = registry.getModelSync(id);
    if (!model) {
      return;
    }
    const changed = new Set(keys);
    for (const { patch } of entry.pending.values()) {
      for (const key of Object.keys(patch)) {
        changed.delete(key);
      }
    }
    getMarimoInternal(model).updateAndEmitDiffs(
      structuredClone(
        Object.fromEntries([...changed].map((k) => [k, entry.confirmed[k]])),
      ),
      preserveUnsaved,
    );
  }

  function settle(id: string, key?: string) {
    const entry = isWidgetModelId(id) && entries.get(id);
    if (entry && key) {
      const draft = entry.pending.get(key);
      if (draft) {
        entry.pending.delete(key);
        refresh(id, entry, Object.keys(draft.patch), true);
      }
    }
  }

  function createModel(
    id: WidgetModelId,
    entry: Entry,
    modelSignal: AbortSignal,
  ) {
    const sends = new Semaphore(1);
    let queued:
      | { draft: Draft; signal: AbortSignal; receipt: Promise<void> }
      | undefined;
    function request() {
      return AbortSignal.any([signal, modelSignal, entry.commands.signal]);
    }
    function client(
      operation: "model.update" | "model.send",
      signal: AbortSignal,
    ) {
      signal.throwIfAborted();
      const notebook = store.get(replica.notebookAtom);
      if (
        notebook?.operations.includes(operation) &&
        store.get(replica.modelsAtom).has(id)
      ) {
        return store.get(replica.backendAtom)?.notebook(notebook.id);
      }
    }
    return new Model(
      structuredClone(entry.confirmed),
      {
        async sendUpdate(patch) {
          const signal = request();
          signal.throwIfAborted();
          if (queued && !queued.signal.aborted) {
            queued.draft.patch = { ...queued.draft.patch, ...patch };
            return queued.receipt;
          }
          const key = idempotencyKey();
          const draft = { patch };
          entry.pending.set(key, draft);
          const mustWait = sends.available === 0;
          const receipt = sends
            .run(async () => {
              if (queued?.draft === draft) {
                queued = undefined;
              }
              const target = client("model.update", signal);
              if (!target?.updateModel) {
                throw new Error("Widget model updates are unavailable");
              }
              const { state, buffers, bufferPaths } = serializeBuffersToBase64(
                draft.patch,
                { useNullPlaceholders: true },
              );
              const result = await target.updateModel(
                id,
                {
                  ...state,
                  ...(buffers.length && {
                    buffers,
                    buffer_paths: bufferPaths,
                  }),
                },
                { idempotencyKey: key, signal },
              );
              if (!result.ok) {
                throw new Error(result.problem.detail ?? result.problem.title);
              }
            })
            .catch((error: unknown) => {
              settle(id, key);
              throw error;
            });
          if (mustWait) {
            queued = { draft, signal, receipt };
          }
          return receipt;
        },
        async sendCustomMessage(content, buffers) {
          // The kernel must see all earlier trait writes before the message.
          queued = undefined;
          const signal = request();
          await sends.run(async () => {
            const target = client("model.send", signal);
            if (!target?.sendModel) {
              throw new Error("Widget model messaging is unavailable");
            }
            const result = await target.sendModel(
              id,
              {
                message: {
                  contract: "marimo.custom.v1",
                  content: JsonValue.parse(content),
                },
                buffers: buffers.map(dataViewToBase64),
              },
              { signal },
            );
            if (!result.ok) {
              throw new Error(result.problem.detail ?? result.problem.title);
            }
          });
        },
      },
      modelSignal,
    );
  }

  function reconcile() {
    const records = store.get(replica.modelsAtom);
    const ready = store.get(replica.notebookAtom);
    for (const [id, entry] of entries) {
      if (records.has(id)) {
        continue;
      }
      if (!entry.commands.signal.aborted) {
        entry.commands.abort();
        const keys = [...entry.pending.values()].flatMap(({ patch }) =>
          Object.keys(patch),
        );
        entry.pending.clear();
        refresh(id, entry, keys);
      }
      // Retain mounted views until the next snapshot identifies survivors.
      if (ready) {
        entries.delete(id);
        registry.delete(id, { keepViews: true });
      }
    }
    for (const [id, record] of records) {
      if (record.contract !== "anywidget.v1" || !isWidgetModelId(id)) {
        continue;
      }
      const existing = entries.get(id);
      if (existing?.record === record) {
        continue;
      }
      const parsed = State.safeParse(record.state);
      if (
        !parsed.success ||
        parsed.data.buffer_paths.length !== parsed.data.buffers.length
      ) {
        Logger.warn("Invalid anywidget state", id);
        continue;
      }
      const { buffer_paths, buffers, ...traits } = parsed.data;
      const confirmed = decodeFromWire({
        state: structuredClone(traits),
        bufferPaths: buffer_paths,
        buffers: buffers.map((b) => base64ToDataView(b as Base64String)),
      });
      const spec = Spec.safeParse(record.config.esm);
      if (spec.success) {
        registry.setSpec(id, spec.data);
      }
      if (existing) {
        if (existing.commands.signal.aborted) {
          existing.commands = new AbortController();
        }
        const keys = new Set([
          ...Object.keys(existing.confirmed),
          ...Object.keys(confirmed),
        ]);
        const changes = [...keys].filter(
          (k) => !isEqual(confirmed[k], existing.confirmed[k]),
        );
        existing.record = record;
        existing.confirmed = confirmed;
        refresh(id, existing, changes);
        continue;
      }
      const entry: Entry = {
        record,
        confirmed,
        commands: new AbortController(),
        pending: new Map(),
      };
      entries.set(id, entry);
      registry.createModel(id, (signal) => createModel(id, entry, signal));
    }
  }
  const unsubscribeModels = store.sub(replica.modelsAtom, reconcile);
  const unsubscribeNotebook = store.sub(replica.notebookAtom, reconcile);
  signal.addEventListener(
    "abort",
    () => {
      unsubscribeModels();
      unsubscribeNotebook();
      for (const id of entries.keys()) {
        registry.delete(id);
      }
      entries.clear();
    },
    { once: true },
  );
  reconcile();
  return {
    settle,
    receive(id: string, content: unknown, buffers: DataView[]) {
      const entry = isWidgetModelId(id) && entries.get(id);
      if (!entry) {
        return false;
      }
      const model = registry.getModelSync(id);
      if (model) {
        getMarimoInternal(model).emitCustomMessage(content, buffers);
      }
      return true;
    },
  };
}
