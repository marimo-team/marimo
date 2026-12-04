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

type ShortcutScope = "completion" | "default";

/**
 * Completion navigation actions only activate while the autocomplete popup is
 * open, so they do not conflict with global or editor shortcuts.
 */
function getShortcutScope(action: HotkeyAction): ShortcutScope {
  return action.startsWith("completion.") ? "completion" : "default";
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

  // Group actions by their scope and normalized key binding
  const keyMap = new Map<
    string,
    { key: string; actions: { action: HotkeyAction; name: string }[] }
  >();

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
    const scopeKey = `${getShortcutScope(action)}:${normalizedKey}`;

    let existing = keyMap.get(scopeKey);
    if (!existing) {
      existing = { key: normalizedKey, actions: [] };
      keyMap.set(scopeKey, existing);
    }

    existing.actions.push({
      action,
      name: hotkey.name,
    });
  }

  // Filter to only groups with duplicates (more than one action per scope+key)
  const duplicates: DuplicateGroup[] = [];
  const duplicateGroupByAction = new Map<HotkeyAction, DuplicateGroup>();

  for (const group of keyMap.values()) {
    if (group.actions.length > 1) {
      duplicates.push(group);
      for (const { action } of group.actions) {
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
      .filter((a) => a.action !== action)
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
