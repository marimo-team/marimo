/* Copyright 2026 Marimo. All rights reserved. */

import {
  JsonValue,
  type ConfigurationOutput,
} from "@marimo-team/client/protocol";
import type { JotaiStore } from "@/core/state/jotai";
import {
  defaultUserConfig,
  type UserConfig,
} from "@/core/config/config-schema";
import { MockExecutions } from "./executions";

export function configurationRecord(
  config: UserConfig = defaultUserConfig(),
): ConfigurationOutput {
  const effective = JsonValue.parse(config);
  if (!effective || typeof effective !== "object" || Array.isArray(effective)) {
    throw new Error("Expected configuration object");
  }
  return {
    effective_config: effective,
    source_values: { user: {} },
    sources: [{ id: "user", label: "User configuration", writable: true }],
    provenance: [],
  };
}

export function seedConfiguration(
  store: JotaiStore,
  config: UserConfig = defaultUserConfig(),
) {
  const replica = MockExecutions.seed(store, []);
  store.set(replica.notebookAtom, {
    ...MockExecutions.notebook(),
    operations: ["notebook.extensions.configuration.set"],
  });
  store.set(replica.configurationAtom, configurationRecord(config));
  return replica;
}
