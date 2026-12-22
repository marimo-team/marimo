/* Copyright 2026 Marimo. All rights reserved. */

import type { ConfigurationOutput } from "@marimo-team/client/protocol";
import { get, has, set, unset, cloneDeep } from "lodash-es";
import { createContext } from "react";
import type { FieldPath } from "react-hook-form";
import {
  defaultUserConfig,
  type UserConfig,
} from "@/core/config/config-schema";

export const sourceNames = {
  user: "User",
  project: "Project",
  notebook: "Notebook",
};
export type Source = keyof typeof sourceNames;
export const sources = Object.keys(sourceNames) as Source[];

export const SettingSourceContext = createContext<{
  source: Source;
  navigate: (source: Source, name?: string) => void;
  reset: (name: FieldPath<UserConfig>) => void;
} | null>(null);

export function settingOrigin(
  record: ConfigurationOutput,
  source: Source,
  name: string,
) {
  const index = sources.indexOf(source);
  const configured = (id: Source) => has(record.source_values[id], name);
  const inherited = sources.slice(0, index).toReversed().find(configured);
  const origin = record.provenance.find(
    (entry) => entry.path.join(".") === name,
  )?.source_id;
  const overriddenBy = sources
    .slice(index + 1)
    .findLast((id) => (origin === undefined ? configured(id) : id === origin));
  const external = record.sources.find(
    (item) =>
      item.id === origin &&
      !["default", "inferred", ...sources].includes(item.id),
  );
  return { configured: configured(source), inherited, overriddenBy, external };
}

export function sourceConfig(
  record: ConfigurationOutput,
  source: Source,
  effective: UserConfig,
) {
  const result = cloneDeep(effective);
  const defaults = record.source_values.default ?? defaultUserConfig();
  // Only unwind paths shadowed by a higher layer. Preserve contextual defaults elsewhere.
  const selected = sources.indexOf(source);
  const layers = sources.slice(0, selected + 1).toReversed();
  for (const { path, source_id } of record.provenance) {
    const index = sources.findIndex((id) => id === source_id);
    if (index <= selected) {
      continue;
    }
    const lower = layers.find((id) => has(record.source_values[id], path));
    const values = lower ? record.source_values[lower] : defaults;
    if (has(values, path)) {
      set(result, path, get(values, path));
    } else {
      unset(result, path);
    }
  }
  return result;
}
