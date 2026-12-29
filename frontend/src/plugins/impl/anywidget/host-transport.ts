/* Copyright 2026 Marimo. All rights reserved. */

import { idempotencyKey, type NotebookClient } from "@marimo-team/client";
import type {
  ModelOutput as RecordModel,
  ModelPatchOutput as ModelPatch,
  ModelWriteRequest,
} from "@marimo-team/client/protocol";
import { AnyWidget } from "@marimo-team/client/widgets/any-widget";
import { isEqualWith } from "lodash-es";
import type { ModelEvent, NotebookReplica } from "@/core/notebook/replica";
import type { JotaiStore } from "@/core/state/jotai";
import { Deferred } from "@/utils/Deferred";
import { Logger } from "@/utils/Logger";
import {
  base64ToDataView,
  dataViewToBase64,
  type Base64String,
} from "@/utils/json/base64";
import { Semaphore } from "@/utils/semaphore";
import { getMarimoInternal, type MarimoComm, Model } from "./model";
import type { WidgetRegistry } from "./registry";
import { decodeFromWire, serializeBuffersToBase64 } from "./serialization";
import { isWidgetModelId, type ModelState, type WidgetModelId } from "./types";

type Client = Pick<NotebookClient, "writeModel" | "sendModelMessage">;

function decodeBuffer(buffer: string): DataView {
  // The host protocol validates Base64Buffer with z.base64().
  return base64ToDataView(buffer as Base64String);
}

function decode(record: ModelWriteRequest): ModelState {
  // The decoder and widget can mutate nested values. Parse an owned copy.
  return decodeFromWire({
    state: AnyWidget.state.parse(record.state),
    bufferPaths: record.buffer_paths,
    buffers: record.buffers?.map(decodeBuffer),
  });
}

function sameBytes(left: unknown, right: unknown) {
  if (left instanceof DataView && right instanceof DataView) {
    if (left.byteLength !== right.byteLength) {
      return false;
    }
    for (let i = 0; i < left.byteLength; i++) {
      if (left.getUint8(i) !== right.getUint8(i)) {
        return false;
      }
    }
    return true;
  }
  return undefined;
}

function decodeFields(
  record: ModelWriteRequest,
  include: (key: string) => boolean,
) {
  const state = Object.fromEntries(
    Object.entries(record.state).filter(([key]) => include(key)),
  );
  const bufferPaths: NonNullable<RecordModel["buffer_paths"]> = [];
  const buffers: string[] = [];
  record.buffer_paths?.forEach((path, index) => {
    if (typeof path[0] === "string" && include(path[0]) && record.buffers) {
      bufferPaths.push(path);
      buffers.push(record.buffers[index]);
    }
  });
  return decode({ state, buffers, buffer_paths: bufferPaths });
}

function createComm({
  id,
  client,
  signal,
  read,
  registry,
}: {
  id: WidgetModelId;
  client: Client;
  signal: AbortSignal;
  read: () => RecordModel | undefined;
  registry: WidgetRegistry;
}) {
  const queue = new Semaphore(1);
  let pending: { version: number; streamed: Deferred<void> } | undefined;
  signal.addEventListener("abort", () => pending?.streamed.resolve(), {
    once: true,
  });
  const latest = new Map<string, string>();

  function confirm(requestId: string, keys: string[]) {
    const record = read();
    const model = registry.getModelSync(id);
    if (!model || !record || signal.aborted) {
      return;
    }

    const accepted = new Set<string>();
    for (const key of keys) {
      if (latest.get(key) === requestId) {
        latest.delete(key);
        accepted.add(key);
      }
    }
    const values = decodeFields(record, (key) => accepted.has(key));
    // set() already fired change listeners. Only emit corrections from Python.
    const changed = [...accepted].filter(
      (key) => !isEqualWith(model.get(key), values[key], sameBytes),
    );
    getMarimoInternal(model).updateAndEmitDiffs(
      Object.fromEntries(changed.map((key) => [key, values[key]])),
      true,
    );
  }

  const comm: MarimoComm<ModelState> = {
    async sendUpdate(changes) {
      const record = read();
      if (!record || signal.aborted) {
        return;
      }
      // Like ipywidgets, keep fields created only by the view local.
      const keys = Object.keys(changes).filter(
        (key) =>
          Object.hasOwn(record.state, key) ||
          record.buffer_paths?.some(([root]) => root === key),
      );
      if (keys.length === 0) {
        return;
      }
      const requestId = idempotencyKey();
      for (const key of keys) {
        latest.set(key, requestId);
      }
      try {
        const { state, buffers, bufferPaths } = serializeBuffersToBase64(
          Object.fromEntries(keys.map((key) => [key, changes[key]])),
          "host",
        );
        const request = {
          state: AnyWidget.state.parse(state),
          ...(buffers.length && { buffers, buffer_paths: bufferPaths }),
        };
        await queue.run(async () => {
          if (signal.aborted) {
            return;
          }
          const reply = await client.writeModel(id, request, {
            signal,
            idempotencyKey: requestId,
          });
          if (!reply.ok) {
            throw new Error(reply.problem.detail ?? reply.problem.title);
          }
          const current = read();
          if (!current || signal.aborted) {
            return;
          }
          const { version } = reply.data;
          if (current.version < version) {
            pending = { version, streamed: new Deferred<void>() };
            await pending.streamed.promise;
            pending = undefined;
          }
          confirm(requestId, keys);
        });
      } catch (error) {
        if (signal.aborted) {
          return;
        }
        confirm(requestId, keys);
        throw error;
      }
    },
    async sendCustomMessage(content, buffers) {
      const request = {
        content: AnyWidget.messages.parse(content),
        buffers: buffers.map(dataViewToBase64),
      };
      await queue.run(async () => {
        if (signal.aborted) {
          return;
        }
        const reply = await client.sendModelMessage(id, request, { signal });
        if (!reply.ok) {
          throw new Error(reply.problem.detail ?? reply.problem.title);
        }
      });
    },
  };

  return {
    comm,
    apply(patch: ModelPatch | RecordModel) {
      const model = registry.getModelSync(id);
      if (model) {
        // Reconcile saved traits from the latest record once the write settles.
        const state = latest.size
          ? decodeFields(patch, (key) => !latest.has(key))
          : decode(patch);
        getMarimoInternal(model).updateAndEmitDiffs(state);
      }
      if (pending && patch.version >= pending.version) {
        pending.streamed.resolve();
      }
    },
  };
}

/** Bind every comm, including children without a mounted React view. */
export function followAnyWidgets({
  store,
  replica,
  registry,
  signal,
}: {
  store: JotaiStore;
  replica: NotebookReplica;
  registry: WidgetRegistry;
  signal: AbortSignal;
}) {
  let client: Client | undefined;
  const channels = new Map<
    WidgetModelId,
    ReturnType<typeof createComm> & { controller: AbortController }
  >();

  function remove(id: string) {
    if (isWidgetModelId(id)) {
      channels.get(id)?.controller.abort();
      if (channels.delete(id)) {
        registry.delete(id);
      }
    }
  }

  function open(record: RecordModel) {
    const { id } = record;
    if (record.contract !== AnyWidget.id) {
      remove(id);
      return;
    }
    if (!client || !isWidgetModelId(id)) {
      return;
    }
    const { esm_spec } = AnyWidget.config.parse(record.config);
    if (esm_spec) {
      registry.setSpec(id, esm_spec);
    }
    const existing = registry.getModelSync(id);
    const current = channels.get(id);
    if (existing && current && !current.controller.signal.aborted) {
      current.apply(record);
      return;
    }
    const state = decode(record);
    const controller = new AbortController();
    const active = controller.signal;
    const channel = createComm({
      id,
      registry,
      client,
      signal: active,
      read: () => store.get(replica.modelsAtom).get(id),
    });
    channels.set(id, { ...channel, controller });
    if (existing) {
      getMarimoInternal(existing).setComm(channel.comm);
      getMarimoInternal(existing).updateAndEmitDiffs(state);
    } else {
      registry.createModel(
        id,
        (runtime) => new Model(state, channel.comm, runtime),
      );
    }
    const unsubscribe = replica.subscribeModelMessages(
      id,
      ({ content, buffers }) => {
        const model = registry.getModelSync(id);
        if (model) {
          getMarimoInternal(model).emitCustomMessage(
            { method: "custom", content },
            buffers?.map(decodeBuffer),
          );
        }
      },
    );
    active.addEventListener("abort", unsubscribe, { once: true });
  }

  signal.addEventListener(
    "abort",
    () => {
      for (const id of channels.keys()) {
        remove(id);
      }
    },
    { once: true },
  );

  function detach() {
    // Retained outputs can keep mounted views across a fresh snapshot.
    for (const channel of channels.values()) {
      channel.controller.abort();
    }
    client = undefined;
  }

  function onModelEvent(event: ModelEvent) {
    switch (event.event) {
      case "notebook.removed":
        for (const id of channels.keys()) {
          remove(id);
        }
        client = undefined;
        return;
      case "reset":
        detach();
        return;
      case "ready": {
        detach();
        const records = store.get(replica.modelsAtom);
        for (const id of channels.keys()) {
          if (records.get(id)?.contract !== AnyWidget.id) {
            remove(id);
          }
        }
        const notebook = store.get(replica.notebookAtom);
        const backend = store.get(replica.backendAtom);
        if (
          !notebook?.operations.includes("model.send") ||
          !notebook.operations.includes("model.write") ||
          !backend
        ) {
          return;
        }
        const api = backend.notebook(notebook.id);
        if (!api.writeModel || !api.sendModelMessage) {
          return;
        }
        client = {
          writeModel: api.writeModel.bind(api),
          sendModelMessage: api.sendModelMessage.bind(api),
        };
        for (const record of records.values()) {
          try {
            open(record);
          } catch (error) {
            remove(record.id);
            Logger.error(`Failed to restore widget ${record.id}`, error);
          }
        }
        return;
      }
      case "model":
        open(event.data.model);
        return;
      case "model.removed":
        remove(event.data.id);
        return;
      case "model.patched": {
        const { patch } = event.data;
        if (isWidgetModelId(patch.id)) {
          channels.get(patch.id)?.apply(patch);
        }
        return;
      }
    }
  }
  return { onModelEvent, active: () => client !== undefined };
}
