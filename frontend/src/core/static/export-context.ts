/* Copyright 2026 Marimo. All rights reserved. */

import type { Getter } from "jotai";
import { hasRunAnyCellAtom } from "@/components/editor/cell/useRunCells";
import type { CellId } from "@/core/cells/ids";
import { autoInstantiateAtom } from "@/core/config/config";
import {
  anyCellShowsRestoredOutputAtom,
  cellShowsRestoredOutputAtom,
} from "@/core/executions";
import { getInitialAppMode } from "@/core/mode";
import { store } from "@/core/state/jotai";

export interface MarimoExportContext {
  trusted: true;
  notebookCode?: string;
}

declare global {
  interface Window {
    __MARIMO_EXPORT_CONTEXT__?: Readonly<MarimoExportContext>;
  }
}

function isMarimoExportContext(
  value: unknown,
): value is Readonly<MarimoExportContext> {
  if (typeof value !== "object" || value === null) {
    return false;
  }

  const candidate = value as MarimoExportContext;
  if (candidate.trusted !== true) {
    return false;
  }
  if (
    candidate.notebookCode !== undefined &&
    typeof candidate.notebookCode !== "string"
  ) {
    return false;
  }
  return true;
}

export function getMarimoExportContext():
  | Readonly<MarimoExportContext>
  | undefined {
  const context = window?.__MARIMO_EXPORT_CONTEXT__;
  return isMarimoExportContext(context) ? context : undefined;
}

export function hasTrustedExportContext(): boolean {
  return getMarimoExportContext()?.trusted === true;
}

/**
 * True when the current page is a context where notebook-authored script
 * execution is expected, and therefore the user has consented (explicitly or
 * by the nature of the page) to running arbitrary notebook content:
 *
 * - the user has run at least one cell, and the output in question is not
 *   restored (see below), OR
 * - a first-party exported notebook page installed a trusted export context
 *   (islands / static exports / Quarto islands), OR
 * - `auto_instantiate` is enabled (the notebook runs on page load by user
 *   configuration), OR
 * - the page was loaded in `read` / app mode (served by marimo as an app).
 *
 * Edit mode before any user interaction is intentionally NOT trusted — that
 * is the only surface where we must prevent notebook-authored content from
 * loading scripts or bypassing HTML sanitization.
 *
 * An output restored from the session file beside the notebook was not
 * produced by the notebook's code, so running some other cell does not
 * vouch for it. `cellId` names the cell whose output is asking; it stays
 * untrusted in edit mode until a run of that cell replaces it. When the
 * cell is unknown (null), no restored output may be on the page.
 */
export function hasTrustedNotebookContext(
  cellId: CellId | null = null,
): boolean {
  return isTrustedNotebookContext(store.get, cellId);
}

/** `hasTrustedNotebookContext` for a jotai getter, so atoms can derive it. */
export function isTrustedNotebookContext(
  get: Getter,
  cellId: CellId | null,
): boolean {
  const hasRunAnyCell = get(hasRunAnyCellAtom);
  const autoInstantiate = get(autoInstantiateAtom);
  const showsRestoredOutput =
    cellId === null
      ? get(anyCellShowsRestoredOutputAtom)
      : get(cellShowsRestoredOutputAtom(cellId));
  if ((hasRunAnyCell && !showsRestoredOutput) || autoInstantiate) {
    return true;
  }
  if (hasTrustedExportContext()) {
    return true;
  }
  try {
    if (getInitialAppMode() === "read") {
      return true;
    }
  } catch {
    // getInitialAppMode throws before mount config is applied; treat as untrusted.
  }
  return false;
}
