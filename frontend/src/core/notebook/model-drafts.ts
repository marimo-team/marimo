/* Copyright 2026 Marimo. All rights reserved. */

import { idempotencyKey, type WidgetModel } from "@marimo-team/client";
import type { JsonValue, Model, ModelId } from "@marimo-team/client/protocol";
import { dequal } from "dequal";
import { atom } from "jotai/vanilla";
import type { z } from "zod";
import { Logger } from "@/utils/Logger";
import type { JotaiStore } from "../state/jotai";
import type { NotebookReplica, ReplicaFrame } from "./replica";

export type ModelState = Record<string, z.ZodType<JsonValue, JsonValue>>;

export interface ModelContract<
  Config = unknown,
  State extends ModelState = ModelState,
> {
  readonly id: string;
  readonly config: z.ZodType<Config>;
  readonly state: z.ZodObject<State>;
}

export type ModelChanges<Config, State extends ModelState> = Parameters<
  WidgetModel<Config, State>["patch"]
>[0];

type Changes = Model["state"];

interface ModelEdit {
  id: ModelId;
  contract: ModelContract;
  changes: Changes;
}

type ModelDrafts = ReturnType<typeof createModelDrafts>;
export const activeModelDraftsAtom = atom<ModelDrafts | null>(null);

/** All views of a model share one pending write and one queued patch. */
export function createModelDrafts({
  store,
  replica,
  frame,
  signal,
}: {
  store: JotaiStore;
  replica: NotebookReplica;
  frame: ReplicaFrame;
  signal: AbortSignal;
}) {
  const bindModelAtom = atom((get) => {
    const notebook = get(replica.notebookAtom);
    const backend = get(replica.backendAtom);
    if (!notebook?.operations.includes("model.write") || !backend) {
      return null;
    }
    const client = backend.notebook(notebook.id);
    return client.model?.bind(client) ?? null;
  });

  interface Draft {
    changes: Changes;
    update: (changes: Changes) => void;
  }
  interface PendingWrite {
    changes: Changes;
    requestId: string;
    streamed: boolean;
    confirmed?: [string, JsonValue | undefined][];
  }
  const drafts = atom(new Map<ModelId, Draft>());

  const patchAtom = atom(null, (get, _set, edit: ModelEdit) => {
    const { id, contract, changes } = edit;
    if (
      signal.aborted ||
      !get(bindModelAtom) ||
      get(replica.modelsAtom).get(id)?.contract !== contract.id
    ) {
      return;
    }
    const draft = get(drafts).get(id);
    if (draft) {
      draft.update(changes);
    } else {
      startWrite(edit);
    }
  });

  function startWrite({ id, contract, changes }: ModelEdit) {
    const source = atom((get) => {
      const record = get(replica.modelsAtom).get(id);
      return (
        record?.contract === contract.id && {
          record,
          displayed: get(frame.modelsAtom).get(id),
          bindModel: get(bindModelAtom),
        }
      );
    });
    const controller = new AbortController();
    let queued: Changes | undefined;
    let pending: PendingWrite | undefined;

    function clear() {
      signal.removeEventListener("abort", clear);
      unsubscribe();
      controller.abort();
      const next = new Map(store.get(drafts));
      next.delete(id);
      store.set(drafts, next);
    }

    function setDraft(changes: Changes) {
      store.set(
        drafts,
        new Map(store.get(drafts)).set(id, { changes, update }),
      );
    }

    function update(next: Changes) {
      queued = queued ? { ...queued, ...next } : next;
      setDraft(pending ? { ...pending.changes, ...queued } : queued);
      void reconcile();
    }

    async function reconcile() {
      if (controller.signal.aborted) {
        return;
      }
      const current = store.get(source);
      if (!current) {
        clear();
        return;
      }
      const { bindModel, record, displayed } = current;
      if (pending) {
        // Another client can overwrite our patch before the HTTP reply.
        pending.streamed ||= record.requestId === pending.requestId;
        if (!pending.confirmed || record !== displayed) {
          return;
        }
        if (
          !pending.streamed &&
          pending.confirmed.some(
            ([key, value]) => !dequal(record.state[key], value),
          )
        ) {
          return;
        }
        pending = undefined;
        if (!queued) {
          clear();
          return;
        }
        setDraft(queued);
      }
      if (!bindModel || !queued) {
        return;
      }
      const write: PendingWrite = {
        changes: queued,
        requestId: idempotencyKey(),
        streamed: false,
      };
      pending = write;
      queued = undefined;
      try {
        const model = bindModel(record, contract);
        const result = await model.patch(write.changes, {
          signal: controller.signal,
          idempotencyKey: write.requestId,
        });
        if (!result.ok) {
          throw new Error(result.problem.detail ?? result.problem.title);
        }
        // The host omits unchanged fields from the stream.
        write.confirmed = Object.entries(result.data.state).filter(
          ([key, value]) => !dequal(value, record.state[key]),
        );
      } catch (error) {
        write.confirmed = [];
        if (!controller.signal.aborted) {
          Logger.warn("Widget update failed", error);
        }
      }
      void reconcile();
    }

    const unsubscribe = store.sub(source, () => void reconcile());
    signal.addEventListener("abort", clear, { once: true });
    update(changes);
  }

  return {
    drafts,
    patchAtom,
    writableAtom: atom((get) => get(bindModelAtom) !== null),
  };
}
