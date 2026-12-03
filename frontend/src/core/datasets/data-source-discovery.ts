/* Copyright 2026 Marimo. All rights reserved. */

import type { DetectedDataSource } from "@marimo-team/client/protocol";
import { atom } from "jotai";
import { activeNotebookFrameAtom } from "../session/active-notebook";

export type { DetectedDataSource };

export const discoveredSourcesAtom = atom((get) => {
  const frame = get(activeNotebookFrameAtom);
  return frame && get(frame.dataSourcesAtom)?.sources;
});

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
