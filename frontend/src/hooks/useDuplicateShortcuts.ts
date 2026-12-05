/* Copyright 2026 Marimo. All rights reserved. */

import { useMemo } from "react";
import type {
  HotkeyAction,
  HotkeyGroup,
  HotkeyProvider,
} from "@/core/hotkeys/hotkeys";

export interface DuplicateGroup {
  key: string;
  actions: { action: HotkeyAction; name: string }[];
}

export interface DuplicateShortcutsResult {
  /** All groups of duplicate shortcuts */
  duplicates: DuplicateGroup[];
  /** Check if a specific action has duplicate shortcuts */
  hasDuplicate: (action: HotkeyAction) => boolean;
  /** Get all actions that share the same shortcut as the given action */
  getDuplicatesFor: (action: HotkeyAction) => HotkeyAction[];
}

/**
 * Normalizes a keyboard shortcut key for comparison.
 * - Converts to lowercase
 * - Replaces + with - for consistent comparison
 * - Trims whitespace
 */
export function normalizeShortcutKey(key: string): string {
  return key.toLowerCase().replaceAll("+", "-").trim();
}

/**
 * Intentional completion/global fallback pairs: while the autocomplete list has
 * options, completion navigation handles the shortcut and prevents the
 * document-level global shortcut from firing; otherwise the event falls through
 * to the global shortcut.
 */
const INTENTIONAL_FALLBACK_PAIRS: readonly (readonly [
  HotkeyAction,
  HotkeyAction,
])[] = [
  ["completion.moveUp", "global.commandPalette"],
  ["completion.moveDown", "global.togglePanel"],
];

function isIntentionalFallbackPair(a: HotkeyAction, b: HotkeyAction): boolean {
  return INTENTIONAL_FALLBACK_PAIRS.some(
    ([first, second]) =>
      (a === first && b === second) || (a === second && b === first),
  );
}

/**
 * Detects duplicate keyboard shortcuts in a hotkey provider.
 * Returns information about which shortcuts are duplicated and provides utilities
 * to check if specific actions have duplicates.
 *
 * This is a pure function that can be tested independently of React.
 *
 * @param hotkeys - The hotkey provider to check for duplicates
 * @param ignoreGroup - Optional group to exclude from duplicate detection (e.g., "Markdown")
 */
export function findDuplicateShortcuts(
  hotkeys: HotkeyProvider,
  ignoreGroup?: HotkeyGroup,
): DuplicateShortcutsResult {
  // Get all groups to check for ignored actions
  const groups = hotkeys.getHotkeyGroups();
  const ignoredActions = ignoreGroup
    ? new Set(groups[ignoreGroup] || [])
    : new Set();

  // Group actions by their normalized key binding
  const keyMap = new Map<string, { action: HotkeyAction; name: string }[]>();

  for (const action of hotkeys.iterate()) {
    // Skip actions in ignored groups
    if (ignoredActions.has(action)) {
      continue;
    }

    const hotkey = hotkeys.getHotkey(action);

    // Skip empty keys (not set)
    if (!hotkey.key || hotkey.key.trim() === "") {
      continue;
    }

    const normalizedKey = normalizeShortcutKey(hotkey.key);

    let existing = keyMap.get(normalizedKey);
    if (!existing) {
      existing = [];
      keyMap.set(normalizedKey, existing);
    }

    existing.push({
      action,
      name: hotkey.name,
    });
  }

  // Filter to only groups with non-exempt conflicts
  const duplicates: DuplicateGroup[] = [];
  const duplicateGroupByAction = new Map<HotkeyAction, DuplicateGroup>();

  for (const [key, actions] of keyMap.entries()) {
    if (actions.length <= 1) {
      continue;
    }

    const conflictingActions = actions.filter(({ action }) =>
      actions.some(
        (other) =>
          other.action !== action &&
          !isIntentionalFallbackPair(action, other.action),
      ),
    );

    if (conflictingActions.length > 1) {
      const group: DuplicateGroup = { key, actions: conflictingActions };
      duplicates.push(group);
      for (const { action } of conflictingActions) {
        duplicateGroupByAction.set(action, group);
      }
    }
  }

  // Helper to check if an action has duplicates
  const hasDuplicate = (action: HotkeyAction): boolean => {
    return duplicateGroupByAction.has(action);
  };

  // Helper to get all duplicates for a specific action
  const getDuplicatesFor = (action: HotkeyAction): HotkeyAction[] => {
    const group = duplicateGroupByAction.get(action);
    if (!group || group.actions.length <= 1) {
      return [];
    }

    return group.actions
      .filter(
        (a) =>
          a.action !== action && !isIntentionalFallbackPair(action, a.action),
      )
      .map((a) => a.action);
  };

  return {
    duplicates,
    hasDuplicate,
    getDuplicatesFor,
  };
}

/**
 * Hook to detect duplicate keyboard shortcuts.
 * Returns information about which shortcuts are duplicated and provides utilities
 * to check if specific actions have duplicates.
 *
 * @param hotkeys - The hotkey provider to check for duplicates
 * @param ignoreGroup - Optional group to exclude from duplicate detection (e.g., "Markdown")
 */
export function useDuplicateShortcuts(
  hotkeys: HotkeyProvider,
  ignoreGroup?: HotkeyGroup,
): DuplicateShortcutsResult {
  return useMemo(
    () => findDuplicateShortcuts(hotkeys, ignoreGroup),
    [hotkeys, ignoreGroup],
  );
}
