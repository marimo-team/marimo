/* Copyright 2026 Marimo. All rights reserved. */

import { atom } from "jotai";
import type { components } from "@marimo-team/marimo-api";
import type { RuntimeId } from "@marimo-team/client/protocol";
import { activeNotebookReplicaAtom } from "../session/active-notebook";
import { store } from "../state/jotai";
import { DiscoverDataSources } from "./request-registry";

export type DetectedDataSource = components["schemas"]["DetectedDataSource"];

export type DataSourceDiscoveryGroup = "database" | "storage";

/** Category filter for UI surfaces. Catalogs ride with databases. */
export function matchesDiscoveryGroup(
  source: DetectedDataSource,
  group?: DataSourceDiscoveryGroup,
): boolean {
  if (!group) {
    return true;
  }
  const isStorage = source.category === "object-storage";
  return isStorage === (group === "storage");
}

/**
 * Live engines and storage used to hide suggestions of the same type.
 */
export interface LiveConnectionSnapshot {
  dialects: readonly string[];
  storageProtocols: ReadonlySet<string>;
  storageBackendTypes: ReadonlySet<string>;
}

/**
 * Whether a detected source already has a live connection of the same type.
 * Match rules come from the kernel on each suggestion.
 */
export function isDetectedSourceConnected(
  source: DetectedDataSource,
  snapshot: LiveConnectionSnapshot,
): boolean {
  const match = source.hidesWhen;
  if (match.kind === "dialect") {
    return match.substrings.some((alias) =>
      snapshot.dialects.some((dialect) => dialect.includes(alias)),
    );
  }

  if (
    match.protocols.some((protocol) => snapshot.storageProtocols.has(protocol))
  ) {
    return true;
  }

  return match.backendTypes.some((backendType) =>
    snapshot.storageBackendTypes.has(backendType),
  );
}

/** A notebook snapshot can arrive before the server has created its session. */
export const discoveryRuntimeIdAtom = atom((get) => {
  const replica = get(activeNotebookReplicaAtom);
  const runtime = replica && get(replica.runtimeAtom);
  return runtime?.state.status === "ready" ? runtime.id : null;
});

let cached:
  | {
      runtimeId: RuntimeId;
      sources: Promise<DetectedDataSource[]>;
    }
  | undefined;

export function fetchDataSourceDiscovery(): Promise<DetectedDataSource[]> {
  const runtimeId = store.get(discoveryRuntimeIdAtom);
  if (runtimeId === null) {
    return Promise.resolve([]);
  }
  if (cached?.runtimeId === runtimeId) {
    return cached.sources;
  }

  const sources = DiscoverDataSources.request({})
    .then((result) => result.sources)
    .catch((error: unknown) => {
      if (cached?.sources === sources) {
        cached = undefined;
      }
      throw error;
    });
  cached = { runtimeId, sources };
  return sources;
}
