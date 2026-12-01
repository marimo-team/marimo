/* Copyright 2026 Marimo. All rights reserved. */

import { atom } from "jotai";
import type { CellId } from "@/core/cells/ids";
import type { ActiveLineInfo } from "@/core/codemirror/cells/line-timing-decorations";
import type { BreakpointsOutput } from "@marimo-team/client/protocol";
import { kioskModeAtom } from "@/core/mode";
import { activeNotebookReplicaAtom } from "@/core/session/active-notebook";
import { Objects } from "@/utils/objects";
import { store } from "@/core/state/jotai";
import { Logger } from "@/utils/Logger";

/**
 * State for the experimental live debugger and line-timing highlight.
 *
 * - `activeLineAtom` holds the cell + line the kernel's frame watcher is
 *   currently executing (driven by `active-line` notifications), plus when
 *   the frontend first saw execution on that line. Only one cell runs at a
 *   time, so a single global value suffices.
 * - `breakpointsAtom` shows the runtime’s breakpoints and pending gutter edits.
 */

export interface ActiveLine {
  cellId: CellId;
  line: number;
  /** When the frontend first saw execution on this (cellId, line). */
  startedAtMs: number;
}

export const pendingPdbInputAtom = atom<{
  cellId: CellId;
  inputId: string;
} | null>(null);

export const activeLineAtom = atom<ActiveLine | null>(null);

/**
 * Update the active line, stamping `startedAtMs` only when the (cellId, line)
 * actually changes, so duplicate notifications (e.g. reconnects) never reset
 * the elapsed-time baseline.
 */
export function setActiveLine(
  next: { cellId: CellId; line: number } | null,
): void {
  const prev = store.get(activeLineAtom);
  if (next === null) {
    store.set(activeLineAtom, null);
    return;
  }
  if (prev?.cellId === next.cellId && prev.line === next.line) {
    return;
  }
  store.set(activeLineAtom, { ...next, startedAtMs: Date.now() });
}

type LinesByCell = ReadonlyMap<CellId, ReadonlySet<number>>;

const confirmedAtom = atom((get) => {
  const replica = get(activeNotebookReplicaAtom);
  return replica && get(replica.breakpointsAtom);
});

interface GutterEdit {
  runtimeId: BreakpointsOutput["runtime_id"];
  lines: LinesByCell;
  pending: Promise<void>;
  untilNextRecord?: BreakpointsOutput;
}

const notebookEditAtom = atom((get) =>
  get(activeNotebookReplicaAtom) ? atom<GutterEdit | null>(null) : null,
);
export const breakpointsAtom = atom((get): LinesByCell => {
  const confirmed = get(confirmedAtom);
  const editAtom = get(notebookEditAtom);
  const edit = editAtom && get(editAtom);
  if (
    edit &&
    edit.runtimeId === confirmed?.runtime_id &&
    (!edit.untilNextRecord || edit.untilNextRecord === confirmed)
  ) {
    return edit.lines;
  }
  return new Map(
    Objects.entries<CellId, number[]>(confirmed?.cells ?? {}).map(
      ([cell, lines]) => [cell, new Set(lines)],
    ),
  );
});

const EMPTY_LINES: ReadonlySet<number> = new Set();

/** Per-cell derived atom: the current debug line for `cellId`, or `null`. */
export function createDebuggerLineAtom(cellId: CellId) {
  return atom((get) => {
    const current = get(activeLineAtom);
    return current?.cellId === cellId ? current.line : null;
  });
}

/** Per-cell derived atom: the active line + start time for `cellId`, or `null`. */
export function createActiveLineInfoAtom(cellId: CellId) {
  return atom((get): ActiveLineInfo | null => {
    const current = get(activeLineAtom);
    return current?.cellId === cellId
      ? { line: current.line, startedAtMs: current.startedAtMs }
      : null;
  });
}

/** Per-cell derived atom: the breakpoint lines for `cellId`. */
export function createCellBreakpointsAtom(cellId: CellId) {
  return atom((get) => get(breakpointsAtom).get(cellId) ?? EMPTY_LINES);
}

function replaceBreakpoints(lines: LinesByCell): void {
  const replica = store.get(activeNotebookReplicaAtom);
  const editAtom = store.get(notebookEditAtom);
  const base = store.get(confirmedAtom);
  const notebook = replica && store.get(replica.notebookAtom);
  if (
    !replica ||
    !editAtom ||
    !base ||
    !notebook ||
    store.get(kioskModeAtom) ||
    !notebook.operations.includes("notebook.extensions.breakpoints.replace")
  ) {
    return;
  }
  const replace = store.get(replica.backendAtom)?.notebook(notebook.id)
    .extensions?.breakpoints.replace;
  if (!replace) {
    return;
  }
  const previous = store.get(editAtom);
  const pending =
    previous?.runtimeId === base.runtime_id
      ? previous.pending
      : Promise.resolve();
  const cells = Objects.fromEntries(
    [...lines].map(([id, values]) => [
      id,
      [...values].toSorted((a, b) => a - b),
    ]),
  );
  // A full replacement must finish before a later click can send its set.
  const send = async () => {
    if (store.get(editAtom) !== edit) {
      return;
    }
    let accepted: GutterEdit | null = null;
    try {
      const sentAgainst = store.get(confirmedAtom);
      if (
        store.get(activeNotebookReplicaAtom) !== replica ||
        store.get(replica.notebookAtom)?.id !== notebook.id ||
        store.get(kioskModeAtom) ||
        sentAgainst?.runtime_id !== base.runtime_id
      ) {
        return;
      }
      const response = await replace({ body: { cells } });
      if (response.ok) {
        // Keep the accepted edit visible until the stream advances. The next
        // record may already include a replacement from another editor.
        if (response.data.runtime_id === base.runtime_id) {
          accepted = { ...edit, untilNextRecord: sentAgainst };
        }
      } else {
        Logger.warn("Failed to update runtime breakpoints", response.problem);
      }
    } catch (error) {
      Logger.warn("Failed to update runtime breakpoints", error);
    } finally {
      if (store.get(editAtom) === edit) {
        store.set(editAtom, accepted);
      }
    }
  };
  const edit: GutterEdit = {
    runtimeId: base.runtime_id,
    lines,
    pending: pending.then(send),
  };
  store.set(editAtom, edit);
}

/** Remove all breakpoints for a cell and sync the full set to the kernel. */
export function clearCellBreakpoints(cellId: CellId): void {
  const prev = store.get(breakpointsAtom);
  if (!prev.has(cellId)) {
    return;
  }
  const next = new Map(prev);
  next.delete(cellId);
  replaceBreakpoints(next);
}

/** Toggle a breakpoint at `(cellId, line)` and sync the full set to the kernel. */
export function toggleBreakpoint(cellId: CellId, line: number): void {
  const prev = store.get(breakpointsAtom);
  const next = new Map(prev);
  const lines = new Set(next.get(cellId) ?? []);
  if (lines.has(line)) {
    lines.delete(line);
  } else {
    lines.add(line);
  }
  if (lines.size > 0) {
    next.set(cellId, lines);
  } else {
    next.delete(cellId);
  }
  replaceBreakpoints(next);
}
