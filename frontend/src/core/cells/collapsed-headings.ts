/* Copyright 2026 Marimo. All rights reserved. */

import type { Getter } from "jotai";
import { z } from "zod";
import { canCollapseOutline } from "@/core/dom/outline";
import { cellOutlineAtom, cellOutputAtom } from "@/core/executions";
import { filenameAtom } from "@/core/saving/file-state";
import type { JotaiStore } from "@/core/state/jotai";
import { NotebookScopedLocalStorage } from "@/utils/storage/typed";
import { cellIdsAtom, cellOutlinesAtom } from "./cells";
import type { CellId } from "./ids";
import { collapsedAtom } from "./layout";
import type { Outline } from "./outline";

const BASE_KEY = "marimo:collapsed-headings";
const CollapsedHeadingsSchema = z.array(z.string());

// Non-subscribing instance for atom actions that only have a Jotai Getter.
const detachedStorage = new NotebookScopedLocalStorage<string[]>(
  BASE_KEY,
  CollapsedHeadingsSchema,
  () => [],
  { store: null, requireFilename: true },
);

function writeKeys(
  storage: NotebookScopedLocalStorage<string[]>,
  keys: ReadonlySet<string>,
): void {
  if (keys.size === 0) {
    storage.remove(BASE_KEY);
  } else {
    storage.set(BASE_KEY, [...keys]);
  }
}

export function clearCollapsedHeadings(filename: string | null): void {
  detachedStorage.removeForFilename(BASE_KEY, filename);
}

/**
 * Compute a stable key for each collapsible heading cell in the notebook,
 * combining its highest heading level, plain-text title, and occurrence
 * index among identical headings.
 */
export function getHeadingKeys(
  cellIds: readonly CellId[],
  outlines: Partial<Record<CellId, Outline>>,
): Map<CellId, string> {
  const counts = new Map<string, number>();
  const keys = new Map<CellId, string>();
  for (const cellId of cellIds) {
    const outline = outlines[cellId];
    if (!outline || !canCollapseOutline(outline)) {
      continue;
    }
    let primary = outline.items[0];
    for (const item of outline.items) {
      if (item.level < primary.level) {
        primary = item;
      }
    }
    if (!primary) {
      continue;
    }
    const base = `${primary.level}:${primary.name}`;
    const occurrence = counts.get(base) ?? 0;
    counts.set(base, occurrence + 1);
    keys.set(cellId, `${base}#${occurrence}`);
  }
  return keys;
}

/**
 * Persist added or removed collapsed heading cells for the current notebook.
 */
export function updateCollapsedHeadingsStorage(
  get: Getter,
  options: { add?: readonly CellId[]; remove?: readonly CellId[] },
): void {
  const filename = get(filenameAtom);
  if (!filename) {
    return;
  }
  const headingKeys = getHeadingKeys(get(cellIdsAtom), get(cellOutlinesAtom));
  const saved = new Set(detachedStorage.getForFilename(BASE_KEY, filename));
  let changed = false;

  for (const cellId of options.add ?? []) {
    const key = headingKeys.get(cellId);
    if (key && !saved.has(key)) {
      saved.add(key);
      changed = true;
    }
  }
  for (const cellId of options.remove ?? []) {
    const key = headingKeys.get(cellId);
    if (key && saved.delete(key)) {
      changed = true;
    }
  }

  if (changed) {
    if (saved.size === 0) {
      detachedStorage.removeForFilename(BASE_KEY, filename);
    } else {
      detachedStorage.setForFilename(BASE_KEY, filename, [...saved]);
    }
  }
}

function hasNonCollapsibleOutput(
  store: JotaiStore,
  outlines: Partial<Record<CellId, Outline>>,
  cellId: CellId,
): boolean {
  const outline = outlines[cellId] ?? store.get(cellOutlineAtom(cellId));
  if (outline !== null) {
    return !canCollapseOutline(outline);
  }
  return store.get(cellOutputAtom(cellId)) !== null;
}

/**
 * Restore saved collapsed headings from localStorage as cell outlines arrive,
 * and keep stored keys in sync if heading positions shift or the file is renamed.
 */
export function followCollapsedHeadings({
  store,
  signal,
}: {
  store: JotaiStore;
  signal: AbortSignal;
}): void {
  const seenKeys = new Map<CellId, string | null>();

  const sync = () => {
    if (!store.get(filenameAtom)) {
      return;
    }
    const cellIds = store.get(cellIdsAtom);
    const outlines = store.get(cellOutlinesAtom);
    const headingKeys = getHeadingKeys(cellIds, outlines);
    const saved = new Set(storage.get(BASE_KEY));
    const collapsed = store.get(collapsedAtom);

    const cellIdSet = new Set(cellIds);
    for (const cellId of seenKeys.keys()) {
      if (!cellIdSet.has(cellId)) {
        seenKeys.delete(cellId);
      }
    }

    let nextCollapsed: Set<CellId> | null = null;
    let savedChanged = false;

    const isStillCollapsedWithKey = (
      targetKey: string,
      excludingCellId: CellId,
    ) => {
      const activeCollapsed = nextCollapsed ?? collapsed;
      return [...activeCollapsed].some(
        (id) => id !== excludingCellId && headingKeys.get(id) === targetKey,
      );
    };

    // First pass: reconcile cells whose previous heading key changed or disappeared
    // before matching new/shifted keys against saved storage, so an inserted
    // earlier duplicate heading does not claim a shifted key.
    for (const cellId of cellIds) {
      const previousKey = seenKeys.get(cellId);
      if (typeof previousKey !== "string") {
        continue;
      }

      const key = headingKeys.get(cellId) ?? null;
      if (key === previousKey) {
        continue;
      }

      if (key === null) {
        if (!hasNonCollapsibleOutput(store, outlines, cellId)) {
          // Outline is temporarily missing (e.g., cleared/re-running); keep
          // the previous key and collapsed state until a new outline arrives.
          continue;
        }
        seenKeys.set(cellId, null);
        if (collapsed.has(cellId)) {
          nextCollapsed ??= new Set(collapsed);
          nextCollapsed.delete(cellId);
          if (
            !isStillCollapsedWithKey(previousKey, cellId) &&
            saved.delete(previousKey)
          ) {
            savedChanged = true;
          }
        }
        continue;
      }

      if (collapsed.has(cellId)) {
        seenKeys.set(cellId, key);
        if (
          !isStillCollapsedWithKey(previousKey, cellId) &&
          saved.delete(previousKey)
        ) {
          savedChanged = true;
        }
        if (!saved.has(key)) {
          saved.add(key);
          savedChanged = true;
        }
      }
    }

    // Second pass: restore collapsed state for newly arrived or shifted-key
    // heading cells that are not already collapsed.
    for (const cellId of cellIds) {
      const key = headingKeys.get(cellId) ?? null;
      const previousKey = seenKeys.get(cellId);
      if (key === null) {
        if (
          previousKey === undefined &&
          hasNonCollapsibleOutput(store, outlines, cellId)
        ) {
          seenKeys.set(cellId, null);
        }
        continue;
      }
      if (previousKey === key) {
        continue;
      }
      seenKeys.set(cellId, key);
      const activeCollapsed = nextCollapsed ?? collapsed;
      if (saved.has(key) && !activeCollapsed.has(cellId)) {
        nextCollapsed ??= new Set(collapsed);
        nextCollapsed.add(cellId);
      }
    }

    if (savedChanged) {
      writeKeys(storage, saved);
    }
    if (nextCollapsed !== null) {
      store.set(collapsedAtom, nextCollapsed);
    }
  };

  const persistCollapsed = (collapsed: ReadonlySet<CellId>) => {
    const headingKeys = getHeadingKeys(
      store.get(cellIdsAtom),
      store.get(cellOutlinesAtom),
    );
    const keys = new Set<string>();
    for (const cellId of collapsed) {
      const key = headingKeys.get(cellId) ?? seenKeys.get(cellId);
      if (key) {
        seenKeys.set(cellId, key);
        keys.add(key);
      }
    }
    writeKeys(storage, keys);
  };

  const storage = new NotebookScopedLocalStorage<string[]>(
    BASE_KEY,
    CollapsedHeadingsSchema,
    () => [],
    {
      store,
      requireFilename: true,
      onFilenameChange: (nextFilename, previousFilename) => {
        if (nextFilename === null) {
          seenKeys.clear();
          return;
        }

        const collapsed = store.get(collapsedAtom);
        if (previousFilename === null) {
          if (collapsed.size > 0) {
            persistCollapsed(collapsed);
          } else {
            seenKeys.clear();
          }
          sync();
          return;
        }

        // Rename: NotebookScopedLocalStorage migrated previousFilename -> nextFilename.
        // Ensure nextFilename stays in sync when previousSaved was empty or collapsed
        // state diverged.
        const saved = new Set(storage.get(BASE_KEY));
        if (saved.size === 0) {
          if (collapsed.size > 0) {
            persistCollapsed(collapsed);
          } else {
            storage.remove(BASE_KEY);
          }
        }
        sync();
      },
    },
  );

  const unsubOutlines = store.sub(cellOutlinesAtom, sync);
  const unsubIds = store.sub(cellIdsAtom, sync);
  signal.addEventListener(
    "abort",
    () => {
      unsubOutlines();
      unsubIds();
      storage.dispose();
    },
    { once: true },
  );

  sync();
}
