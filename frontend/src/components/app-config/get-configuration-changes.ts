/* Copyright 2026 Marimo. All rights reserved. */

import {
  JsonValue,
  type ConfigurationChange,
} from "@marimo-team/client/protocol";
import { get } from "lodash-es";
import type { FieldPath } from "react-hook-form";
import type { UserConfig } from "@/core/config/config-schema";

// These editors replace a collection rather than editing its individual keys.
const COLLECTION_FIELDS: ReadonlySet<string> = new Set<FieldPath<UserConfig>>([
  "ai.custom_providers",
  "cache.store",
  "keymap.overrides",
  "mcp.mcpServers",
  "signing.trusted_signers",
]);

const MODEL_FIELDS = [
  ["ai", "models", "displayed_models"],
  ["ai", "models", "custom_models"],
];

function isDirty(dirty: unknown): boolean {
  return (
    dirty === true ||
    (typeof dirty === "object" &&
      dirty !== null &&
      Object.values(dirty).some(isDirty))
  );
}

export function getDirtyConfigurationChanges(
  values: Record<string, unknown>,
  dirtyFields: unknown,
  touchedFields?: unknown,
): ConfigurationChange[] {
  const changes = new Map<string, ConfigurationChange>();
  function change(path: string[], value: unknown) {
    if (value === undefined) {
      return;
    }
    changes.set(
      JSON.stringify(path),
      value === null
        ? { path, unset: true }
        : // Match request serialization: undefined object properties are omitted.
          { path, value: JsonValue.parse(JSON.parse(JSON.stringify(value))) },
    );
  }
  function visit(value: unknown, dirty: unknown, path: string[]) {
    if (!isDirty(dirty) || value === undefined) {
      return;
    }
    if (
      value !== null &&
      typeof value === "object" &&
      !Array.isArray(value) &&
      !COLLECTION_FIELDS.has(path.join("."))
    ) {
      for (const [key, child] of Object.entries(value)) {
        visit(child, dirty === true ? true : get(dirty, [key]), [...path, key]);
      }
    } else {
      change(path, value);
    }
  }
  visit(values, dirtyFields, []);
  // RHF can omit dirty state for a model list explicitly cleared to its default.
  if (MODEL_FIELDS.some((path) => get(touchedFields, path) === true)) {
    for (const path of MODEL_FIELDS) {
      change(path, get(values, path) ?? []);
    }
  }
  return [...changes.values()];
}
