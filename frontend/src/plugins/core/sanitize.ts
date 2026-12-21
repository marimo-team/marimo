/* Copyright 2026 Marimo. All rights reserved. */
import { atom, useAtomValue } from "jotai";
import { atomFamily } from "jotai/utils";
import type { CellId } from "@/core/cells/ids";
import { isTrustedNotebookContext } from "@/core/static/export-context";
import { useOutputCell } from "./output-cell";

// Re-export so existing consumers don't break.
export { sanitizeHtml } from "./sanitize-html";

/**
 * Whether to sanitize the html of a cell's output, or of the page when the
 * cell is unknown. Sanitizes exactly where `hasTrustedNotebookContext` is
 * false. Kept as jotai atoms so consumers re-render when trust changes,
 * e.g. after the user runs a cell.
 */
const sanitizeHtmlAtom = atomFamily((cellId: CellId | null) =>
  atom((get) => !isTrustedNotebookContext(get, cellId)),
);

/**
 * Whether to sanitize the html of the output that is rendering.
 */
export function useSanitizeHtml() {
  return useAtomValue(sanitizeHtmlAtom(useOutputCell()));
}
