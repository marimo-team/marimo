/* Copyright 2026 Marimo. All rights reserved. */
import type { JsonValue } from "@marimo-team/client/protocol";
import { atom, type createStore } from "jotai/vanilla";
import { idempotencyKey, type NotebookClient } from "@marimo-team/client";
import { Logger } from "@/utils/Logger";

interface Draft {
  key: string;
  value: JsonValue;
}

/** Serialize HTTP submissions per model. A 202 releases the next request;
 * only a matching stream outcome releases the visible draft. */
export function createModelDrafts(
  store: ReturnType<typeof createStore>,
  target: (
    id: string,
  ) => Partial<Pick<NotebookClient, "updateModel">> | undefined,
) {
  const drafts = atom<ReadonlyMap<string, Draft>>(new Map());
  const previews = atom<ReadonlyMap<string, Draft>>(new Map());
  const visibleDrafts = atom((get) => {
    const preview = get(previews);
    return preview.size ? new Map([...get(drafts), ...preview]) : get(drafts);
  });
  const sending = new Map<string, string>();

  function remove(id: string, from = drafts) {
    store.set(from, (old) => {
      if (!old.has(id)) {
        return old;
      }
      const next = new Map(old);
      next.delete(id);
      return next;
    });
  }

  function settle(id: string, key: string | undefined) {
    if (key && store.get(drafts).get(id)?.key === key) {
      remove(id);
    }
  }

  async function submit(id: string, draft: Draft) {
    const client = target(id);
    if (!client?.updateModel) {
      settle(id, draft.key);
      return;
    }
    sending.set(id, draft.key);
    try {
      const result = await client.updateModel(
        id,
        { value: draft.value },
        { idempotencyKey: draft.key },
      );
      if (!result.ok) {
        Logger.warn("Model write rejected", result.problem);
        settle(id, draft.key);
      }
    } catch (error) {
      Logger.warn("Model write failed", error);
      settle(id, draft.key);
    } finally {
      if (sending.get(id) === draft.key) {
        sending.delete(id);
        const next = store.get(drafts).get(id);
        if (next && next.key !== draft.key) {
          void submit(id, next);
        }
      }
    }
  }

  return {
    drafts: visibleDrafts,
    preview(id: string, owner: string, value?: JsonValue) {
      if (value !== undefined) {
        store.set(previews, (old) =>
          new Map(old).set(id, { key: owner, value }),
        );
      } else if (store.get(previews).get(id)?.key === owner) {
        remove(id, previews);
      }
    },
    write(id: string, value: JsonValue) {
      const draft = { key: idempotencyKey(), value };
      store.set(drafts, (old) => new Map(old).set(id, draft));
      if (!sending.has(id)) {
        void submit(id, draft);
      }
    },
    settle,
    forget(id: string) {
      sending.delete(id);
      remove(id, previews);
      remove(id);
    },
    reset() {
      sending.clear();
      if (store.get(previews).size) {
        store.set(previews, new Map());
      }
      if (store.get(drafts).size) {
        store.set(drafts, new Map());
      }
    },
  };
}
