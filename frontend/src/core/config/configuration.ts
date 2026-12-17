/* Copyright 2026 Marimo. All rights reserved. */

import type {
  ConfigurationChange,
  ConfigurationOutput,
} from "@marimo-team/client/protocol";
import { atom } from "jotai";
import { kioskModeAtom } from "../mode";
import {
  activeNotebookFrameAtom,
  activeNotebookReplicaAtom,
} from "../session/active-notebook";
import { store } from "../state/jotai";
import type { UserConfig } from "./config-schema";

export const configurationAtom = atom((get) => {
  const replica = get(activeNotebookReplicaAtom);
  return replica ? get(replica.configurationAtom) : null;
});

export const displayedConfigurationAtom = atom((get) => {
  const frame = get(activeNotebookFrameAtom);
  return frame ? get(frame.configurationAtom) : null;
});

export const canEditConfigurationAtom = atom((get) => {
  const replica = get(activeNotebookReplicaAtom);
  const notebook = replica && get(replica.notebookAtom);
  return Boolean(
    !get(kioskModeAtom) &&
    notebook?.operations.includes("notebook.extensions.configuration.set") &&
    get(configurationAtom)?.sources.some(
      (source) => source.id === "user" && source.writable,
    ),
  );
});

export function effectiveConfiguration(
  record: ConfigurationOutput,
): UserConfig {
  // Python validates and resolves this opaque JSON payload; don't apply UI defaults.
  return record.effective_config as unknown as UserConfig;
}

const pending = new WeakMap<object, Promise<unknown>>();

export async function saveConfiguration(
  changes: ConfigurationChange[],
  sourceId = "user",
): Promise<null> {
  const replica = store.get(activeNotebookReplicaAtom);
  const notebook = replica && store.get(replica.notebookAtom);
  if (!replica || !notebook || !store.get(canEditConfigurationAtom)) {
    throw new Error("Open an editable notebook to change configuration.");
  }
  const backend = store.get(replica.backendAtom);
  const set = backend?.notebook(notebook.id).extensions?.configuration.set;
  if (!set) {
    throw new Error("Configuration editing is unavailable.");
  }
  if (changes.length === 0) {
    return null;
  }
  const previous = pending.get(replica) ?? Promise.resolve();
  const operation = previous
    .catch(() => undefined)
    .then(async () => {
      if (
        store.get(activeNotebookReplicaAtom) !== replica ||
        store.get(replica.notebookAtom)?.id !== notebook.id ||
        store.get(replica.backendAtom) !== backend ||
        !store.get(canEditConfigurationAtom)
      ) {
        throw new Error(
          "The notebook changed before configuration could be saved.",
        );
      }
      if (
        !store
          .get(configurationAtom)
          ?.sources.some((source) => source.id === sourceId && source.writable)
      ) {
        throw new Error(
          "This configuration source is unavailable or read-only.",
        );
      }
      const result = await set({ body: { source_id: sourceId, changes } });
      if (!result.ok) {
        throw new Error(result.problem.detail ?? result.problem.title);
      }
    });
  pending.set(replica, operation);
  try {
    await operation;
  } finally {
    if (pending.get(replica) === operation) {
      pending.delete(replica);
    }
  }
  return null;
}
