/* Copyright 2026 Marimo. All rights reserved. */

import type {
  ConfigurationChange,
  ConfigurationOutput,
} from "@marimo-team/client/protocol";
import { JsonValue } from "@marimo-team/client/protocol";
import { atom } from "jotai";
import { z } from "zod";
import {
  activeNotebookFrameAtom,
  activeNotebookReplicaAtom,
} from "../session/active-notebook";
import { store } from "../state/jotai";
import { UserConfigSchema, type UserConfig } from "./config-schema";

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

export function configurationShape(schema: z.core.$ZodType): z.core.$ZodType {
  if (
    schema instanceof z.ZodOptional ||
    schema instanceof z.ZodNullable ||
    schema instanceof z.ZodDefault ||
    schema instanceof z.ZodPrefault
  ) {
    return configurationShape(schema.unwrap());
  }
  return schema;
}

/** Adapt existing form patches without interpreting configuration values. */
export function configurationChanges(
  patch: Record<string, unknown>,
): ConfigurationChange[] {
  const changes: ConfigurationChange[] = [];
  function visit(
    values: Record<string, unknown>,
    schema: z.core.$ZodType | undefined,
    path: string[],
  ) {
    const shape = schema && configurationShape(schema);
    for (const [key, value] of Object.entries(values)) {
      if (value === undefined) {
        continue;
      }
      const field = shape instanceof z.ZodObject ? shape.shape[key] : undefined;
      const fieldPath = [...path, key];
      if (
        field &&
        configurationShape(field) instanceof z.ZodObject &&
        value !== null &&
        typeof value === "object" &&
        !Array.isArray(value)
      ) {
        visit(z.record(z.string(), z.unknown()).parse(value), field, fieldPath);
      } else {
        changes.push(
          value === null
            ? { path: fieldPath, unset: true }
            : { path: fieldPath, value: JsonValue.parse(value) },
        );
      }
    }
  }
  visit(patch, UserConfigSchema, []);
  return changes;
}

const pending = new WeakMap<object, Promise<unknown>>();

export async function saveConfiguration(
  patch: Record<string, unknown>,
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
  const changes = configurationChanges(patch);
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
      const result = await set({ body: { source_id: "user", changes } });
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
