/* Copyright 2026 Marimo. All rights reserved. */

/** Notebook operations that edit the document and then adjust the editor. */

import { historyField } from "@codemirror/commands";
import {
  atom,
  type Getter,
  type Setter,
  useStore,
  type WritableAtom,
} from "jotai";
import { scrollAndHighlightCell } from "@/components/editor/links/cell-link";
import {
  cellExecutionInputsAtom,
  cellOutlineAtom,
  clearCellOutputs,
  runningCellIds,
} from "@/core/executions";
import type { EditableDocument } from "@/core/notebook/document";
import { Logger } from "@/utils/Logger";
import { clamp } from "@/utils/math";
import { prepareCellCodeUpdate } from "../codemirror/language/cell-code";
import { splitEditor } from "../codemirror/language/utils";
import type { SerializedEditorState } from "../codemirror/types";
import { canCollapseOutline } from "../dom/outline";
import type { CellConfig } from "../network/types";
import { filenameAtom } from "../saving/file-state";
import { type JotaiStore, store } from "../state/jotai";
import {
  clearCollapsedHeadings,
  updateCollapsedHeadingsStorage,
} from "./collapsed-headings";
import {
  addColumnAtom,
  addColumnBreakpointAtom,
  compactColumnsAtom,
  deleteColumnAtom,
  dropCellOverCellAtom,
  dropCellOverColumnAtom,
  mergeAllColumnsAtom,
  moveCellAtom,
  moveColumnAtom,
  moveCellsRelativeToAtom,
  moveCellToIndexAtom,
  placeCells,
  sendToBottomAtom,
  sendToTopAtom,
} from "./arrange";
import {
  type DeletedCell,
  getNotebookActionsForStore,
  notebookAtom,
  notebookReducer,
  releaseCellAtoms,
} from "./cells";
import { resolveColumns } from "./columns";
import { consoleExecution } from "./execution-console";
import { documentOf, focusWhenMounted, modelOf } from "./edit";
import {
  isCodeHidden,
  restoredEditorStatesAtom,
  shownHiddenCodeAtom,
} from "./editor";
import { CellId, SCRATCH_CELL_ID, SETUP_CELL_ID } from "./ids";
import {
  type CellColumnId,
  collapsedAtom,
  columnOf,
  findColumn,
  foldOf,
  foldsAfter,
  foldsHiding,
  layoutAtom,
} from "./layout";
import {
  focusAndScrollCellIntoView,
  scrollToBottom,
  scrollToTop,
} from "./scrollCellIntoView";

export interface CreateCellOptions {
  /** Place the cell after this one. */
  after?: CellId | null;
  /** Place the cell before this one. */
  before?: CellId | null;
  /** Without an anchor, the column to append to. The first by default. */
  endOf?: CellColumnId;
  /** The id to create with, for callers that refer to the cell before it exists. */
  id?: CellId;
  code?: string;
  name?: string;
  /** The cell's config. Its column follows from the placement. */
  config?: Partial<Omit<CellConfig, "column">>;
  /** Scroll to and focus the cell once it mounts. On by default. */
  focus?: boolean;
  /** Create nothing when a cell already has this code. */
  skipIfCodeExists?: boolean;
}

export type CreateCell = (options?: CreateCellOptions) => CellId | null;

function hasCellWithCode(document: EditableDocument, code: string): boolean {
  for (const cell of document.cells.values()) {
    if (cell.code === code) {
      return true;
    }
  }
  return false;
}

/** Create a cell. Returns its id, or null when it was skipped. */
export const createCellAtom = atom(
  null,
  (get, set, options: CreateCellOptions = {}): CellId | null => {
    const { code = "", focus = true } = options;
    const document = documentOf(get);
    if (options.skipIfCodeExists && hasCellWithCode(document, code)) {
      return null;
    }
    const layout = get(layoutAtom);

    // The document knows cells and order. Columns come from each cell's
    // `column` config, which the cell before it provides unless it starts a
    // column, so a cell placed first in a later column names its column.
    let placement: { after?: CellId; before?: CellId } = {};
    let column: number | null = null;
    // The cell the new one comes right after, whose folds would hide it.
    let follows: CellId | undefined;
    if (options.after) {
      // A folded header hides the cells after it, so a cell placed after
      // the header goes after its fold.
      follows = foldOf(layout, options.after)?.at(-1) ?? options.after;
      placement = { after: follows };
    } else if (options.before) {
      const target = columnOf(layout, options.before);
      const index = layout.columns.indexOf(target);
      placement = { before: options.before };
      follows = target.ids[target.ids.indexOf(options.before) - 1];
      if (index > 0 && target.ids[0] === options.before) {
        column = index;
      }
    } else {
      const target =
        (options.endOf && findColumn(layout, options.endOf)) ??
        layout.columns[0];
      const last = target.ids.at(-1);
      if (last !== undefined) {
        follows = last;
        placement = { after: last };
      } else if (layout.columns.length > 1) {
        column = layout.columns.indexOf(target);
      }
    }
    const id = options.id ?? CellId.create();
    const config = { ...options.config, column };
    set(modelOf(get).editAtom, (tx) => {
      tx.createCell({ id, code, name: options.name, config }, placement);
      // Only a column's first cell carries its index, as the file is written.
      if (column !== null && options.before) {
        tx.updateConfig(options.before, { column: null });
      }
    });
    if (focus) {
      // The new cell has no heading, so every section that runs past the
      // cell before it holds it too. Those open, so the cell is on the page.
      const hiding = follows === undefined ? [] : foldsAfter(layout, follows);
      unfoldSections(get, set, hiding);
      focusWhenMounted(set, id);
      // Hidden code stays showing until the cell is blurred for the first time.
      if (config.hide_code) {
        set(shownHiddenCodeAtom, (cells) => new Set([...cells, id]));
      }
    }
    return id;
  },
);

/**
 * Write a cell's code, or nothing for a cell the document no longer has.
 * A mounted editor follows the document.
 */
export const setCellCodeAtom = atom(
  null,
  (get, set, { cellId, code }: { cellId: CellId; code: string }): void => {
    if (!documentOf(get).cells.has(cellId)) {
      return;
    }
    set(modelOf(get).editAtom, (tx) => tx.setCode(cellId, code));
  },
);

/**
 * Split a cell at its cursor. The text before stays, the text after
 * becomes a new cell below, which is focused. Returns the new cell's id,
 * or null for a cell without an editor.
 */
export const splitCellAtom = atom(
  null,
  (get, set, { cellId }: { cellId: CellId }): CellId | null => {
    const view = get(notebookAtom).cellHandles[cellId]?.current?.editorView;
    if (!view) {
      return null;
    }
    const { beforeCursorCode, afterCursorCode } = splitEditor(view);
    const update = prepareCellCodeUpdate(view.state, beforeCursorCode);
    if (update) {
      view.dispatch(update);
    }
    const id = CellId.create();
    set(modelOf(get).editAtom, (tx) => {
      tx.setCode(cellId, beforeCursorCode);
      tx.createCell({ id, code: afterCursorCode }, { after: cellId });
    });
    clearOutput(get, set, cellId);
    focusWhenMounted(set, id);
    return id;
  },
);

/** Undo a split: the cell takes its code back and the cell split off goes. */
export const undoSplitCellAtom = atom(
  null,
  (
    get,
    set,
    {
      cellId,
      newCellId,
      snapshot,
    }: { cellId: CellId; newCellId: CellId; snapshot: string },
  ): void => {
    const view = get(notebookAtom).cellHandles[cellId]?.current?.editorView;
    const update = view && prepareCellCodeUpdate(view.state, snapshot);
    if (view && update) {
      view.dispatch(update);
    }
    const document = documentOf(get);
    set(modelOf(get).editAtom, (tx) => {
      tx.setCode(cellId, snapshot);
      if (document.cells.has(newCellId)) {
        tx.deleteCell(newCellId);
      }
    });
    releaseCellAtoms(newCellId);
    clearOutput(get, set, cellId);
  },
);

/** The output belonged to the code before the change; neither version has run. */
function clearOutput(get: Getter, set: Setter, cellId: CellId): void {
  clearOutputs({ get, set }, [cellId]);
}

/**
 * Hide what `cellIds` show, in the output area and the console.
 *
 * The output stays hidden until a newer result lands. A prompt the kernel
 * is still waiting on stays, since the cell cannot finish without it.
 */
function clearOutputs(
  store: { get: Getter; set: Setter },
  cellIds: readonly CellId[],
): void {
  clearCellOutputs(store, cellIds);
  for (const cellId of cellIds) {
    store.set(clearCellConsoleOutputAtom, { cellId });
  }
}

export const clearCellConsoleOutputAtom = atom(
  null,
  (get, set, { cellId }: { cellId: CellId }) => {
    const execution = consoleExecution(get, cellId);
    const clearedConsole = execution && {
      executionId: execution.record.id,
      seq: execution.lastSeq ?? -1,
      prompts: new Set(
        [...execution.items.values()]
          .filter((item) => item.kind === "input" && item.status === "pending")
          .map((item) => item.id),
      ),
    };
    set(notebookAtom, (state) =>
      notebookReducer(state, {
        type: "clearCellConsole",
        payload: { cellId, clearedConsole },
      }),
    );
  },
);

/** Clear one cell's output. */
export const clearCellOutputAtom = atom(
  null,
  (get, set, { cellId }: { cellId: CellId }): void => {
    clearOutputs({ get, set }, [cellId]);
  },
);

/** Clear every cell's output. */
export const clearAllCellOutputsAtom = atom(null, (get, set): void => {
  clearOutputs({ get, set }, get(notebookAtom).cellIds);
});

/**
 * Focus the cell before or after `cellId`. Past the edge of the column,
 * create one there, unless `create` is false.
 */
export const moveToNextCellAtom = atom(
  null,
  (
    get,
    set,
    {
      cellId,
      before,
      create = true,
    }: { cellId: CellId; before: boolean; create?: boolean },
  ): void => {
    if (cellId === SCRATCH_CELL_ID) {
      return;
    }
    const { visible } = columnOf(get(layoutAtom), cellId);
    const index = visible.indexOf(cellId);
    const nextIndex = before ? index - 1 : index + 1;
    if (index === -1 || nextIndex < 0 || nextIndex >= visible.length) {
      if (create) {
        set(createCellAtom, before ? { before: cellId } : { after: cellId });
      }
      return;
    }
    focusOnPage(get, visible[nextIndex], before ? "bottom" : "top");
  },
);

/** Focus a cell on the page, scrolling to it. */
function focusOnPage(
  get: Getter,
  cellId: CellId,
  codeFocus: "top" | "bottom" | undefined,
): void {
  const notebook = get(notebookAtom);
  focusAndScrollCellIntoView({
    cellId,
    cell: notebook.cellHandles[cellId],
    isCodeHidden: isCodeHidden(
      notebook.cellData[cellId]?.config.hide_code,
      get(shownHiddenCodeAtom),
      cellId,
    ),
    codeFocus,
    variableName: undefined,
  });
}

/** Focus the visible cell before, after, or at `cellId` within its column. */
export const focusCellAtom = atom(
  null,
  (
    get,
    _set,
    { cellId, where }: { cellId: CellId; where: "before" | "after" | "exact" },
  ): void => {
    const { visible } = columnOf(get(layoutAtom), cellId);
    const index = visible.indexOf(cellId);
    if (index === -1) {
      return;
    }
    const offset = where === "before" ? -1 : where === "after" ? 1 : 0;
    const target = clamp(index + offset, 0, visible.length - 1);
    focusOnPage(get, visible[target], where === "after" ? "top" : "bottom");
  },
);

/** Focus the first visible cell of the first column. */
export const focusTopCellAtom = atom(null, (get): void => {
  const first = get(layoutAtom).columns[0]?.visible[0];
  if (first === undefined) {
    return;
  }
  focusOnPage(get, first, undefined);
  scrollToTop();
});

/** Focus the last visible cell of the last column. */
export const focusBottomCellAtom = atom(null, (get): void => {
  const last = get(layoutAtom).columns.at(-1)?.visible.at(-1);
  if (last === undefined) {
    return;
  }
  focusOnPage(get, last, undefined);
  scrollToBottom();
});

// Folding ---------------------------------------------------------------------
//
// A folded header hides the cells of its section. Which headers are folded is
// editor state; the section each one hides derives from the outlines.

function unfoldSections(
  get: Getter,
  set: Setter,
  headers: readonly CellId[],
): void {
  if (headers.length === 0) {
    return;
  }
  updateCollapsedHeadingsStorage(get, { remove: headers });
  set(collapsedAtom, (collapsed) => {
    const next = new Set(collapsed);
    for (const header of headers) {
      next.delete(header);
    }
    return next;
  });
}

/** Fold the section under `cellId`, if its output has a heading. */
export const collapseCellAtom = atom(
  null,
  (get, set, { cellId }: { cellId: CellId }): void => {
    if (!canCollapseOutline(get(cellOutlineAtom(cellId)))) {
      return;
    }
    set(collapsedAtom, (collapsed) => new Set([...collapsed, cellId]));
    updateCollapsedHeadingsStorage(get, { add: [cellId] });
    focusWhenMounted(set, cellId);
  },
);

/** Unfold the section under `cellId`. */
export const expandCellAtom = atom(
  null,
  (get, set, { cellId }: { cellId: CellId }): void => {
    unfoldSections(get, set, [cellId]);
    focusWhenMounted(set, cellId);
  },
);

/** Fold every section in the notebook. */
export const collapseAllCellsAtom = atom(null, (get, set): void => {
  const collapsible = get(notebookAtom).cellIds.filter((id) =>
    canCollapseOutline(get(cellOutlineAtom(id))),
  );
  set(collapsedAtom, new Set(collapsible));
  updateCollapsedHeadingsStorage(get, { add: collapsible });
});

/** Unfold every section. */
export const expandAllCellsAtom = atom(null, (get, set): void => {
  set(collapsedAtom, new Set());
  clearCollapsedHeadings(get(filenameAtom));
});

/** Unfold whatever hides `cellId`, so it is on the page. */
export const showCellIfHiddenAtom = atom(
  null,
  (get, set, { cellId }: { cellId: CellId }): void => {
    unfoldSections(get, set, foldsHiding(get(layoutAtom), cellId));
  },
);

/** Focus the setup cell, creating it at the top with `code` if it is missing. */
export const addSetupCellAtom = atom(
  null,
  (get, set, { code }: { code?: string } = {}): void => {
    const { cellIds } = get(notebookAtom);
    if (cellIds.includes(SETUP_CELL_ID)) {
      focusWhenMounted(set, SETUP_CELL_ID);
      return;
    }
    // The setup cell leads the first column, which may be empty.
    const first = get(layoutAtom).columns[0];
    set(createCellAtom, {
      id: SETUP_CELL_ID,
      name: SETUP_CELL_ID,
      code: code ?? "",
      ...(first.ids.length > 0
        ? { before: first.ids[0] }
        : { endOf: first.id }),
    });
  },
);

/**
 * Create the setup cell with `code`, or append `code` to the one that exists.
 */
export const addOrAppendSetupCellAtom = atom(
  null,
  (get, set, { code }: { code: string }): void => {
    const setup = documentOf(get).cells.get(SETUP_CELL_ID);
    if (setup === undefined) {
      set(addSetupCellAtom, { code });
      return;
    }
    // Withheld source keeps the code this client has.
    const existing =
      setup.code ?? get(notebookAtom).cellData[SETUP_CELL_ID]?.code ?? "";
    set(setCellCodeAtom, {
      cellId: SETUP_CELL_ID,
      code: existing.trim() ? `${existing.trimEnd()}\n\n${code}` : code,
    });
  },
);

/**
 * Delete cells, keeping them in the history for undo. The notebook keeps at
 * least one cell. Returns false when nothing was deleted.
 */
export const deleteCellsAtom = atom(
  null,
  (get, set, { cellIds }: { cellIds: CellId[] }): boolean => {
    const document = documentOf(get);
    const notebook = get(notebookAtom);
    const requested = new Set(cellIds);
    for (const id of cellIds) {
      if (!document.cells.has(id)) {
        // Expected for kernel-only cells or a cell another client removed.
        Logger.warn("Skipping delete for missing cellId", { cellId: id });
      }
    }
    const order = document.order;
    const deleting = order.flatMap((id) => {
      const cell = document.cells.get(id);
      return cell !== undefined && requested.has(id) ? [cell] : [];
    });
    if (deleting.length === order.length) {
      deleting.pop();
    }
    if (deleting.length === 0) {
      return false;
    }
    const gone = new Set(deleting.map((cell) => cell.id));
    const firstSurvivor = order.find((id) => !gone.has(id));

    const cells: DeletedCell[] = deleting.map((cell) => {
      const id = cell.id;
      const index = order.indexOf(id);
      const code = cell.code ?? notebook.cellData[id]?.code ?? "";
      const editorView = notebook.cellHandles[id]?.current?.editorView;
      const serializedEditorState: SerializedEditorState | null =
        editorView?.state.toJSON({ history: historyField }) ?? null;
      if (serializedEditorState) {
        serializedEditorState.doc = code;
      }
      return {
        cell: { id, code, name: cell.name, config: cell.config },
        // Anchor to the cell before it, which undo restores first if it is
        // also being deleted. The first cell anchors to the next survivor.
        placement:
          index > 0 ? { after: order[index - 1] } : { before: firstSurvivor },
        serializedEditorState,
      };
    });

    // Focus the nearest visible survivor in the column, looking up before down.
    const first = deleting[0].id;
    const column = columnOf(get(layoutAtom), first);
    const ids = column.visible.includes(first) ? column.visible : column.ids;
    const at = ids.indexOf(first);
    const scrollKey =
      ids.slice(0, at).findLast((id) => !gone.has(id)) ??
      ids.slice(at + 1).find((id) => !gone.has(id)) ??
      null;

    const collapsedDeleted = [...gone].filter((id) =>
      get(collapsedAtom).has(id),
    );
    if (collapsedDeleted.length > 0) {
      unfoldSections(get, set, collapsedDeleted);
    }

    const columns = resolveColumns(document);
    set(modelOf(get).editAtom, (tx) => {
      // A cell without a `column` config takes the column of the cell before
      // it, so a survivor that followed a deleted cell names its own.
      let previous: CellId | null = null;
      let followsDeleted = false;
      for (const id of order) {
        if (gone.has(id)) {
          followsDeleted = true;
          continue;
        }
        const inherited = previous === null ? 0 : columns.get(previous);
        if (
          followsDeleted &&
          document.cells.get(id)?.config.column == null &&
          inherited !== columns.get(id)
        ) {
          tx.updateConfig(id, { column: columns.get(id) });
        }
        previous = id;
        followsDeleted = false;
      }
      for (const id of gone) {
        tx.deleteCell(id);
      }
    });
    for (const id of gone) {
      releaseCellAtoms(id);
    }
    set(shownHiddenCodeAtom, (cells) =>
      cells.size === 0
        ? cells
        : new Set([...cells].filter((id) => !gone.has(id))),
    );
    set(restoredEditorStatesAtom, (states) =>
      [...states.keys()].some((id) => gone.has(id))
        ? new Map([...states].filter(([id]) => !gone.has(id)))
        : states,
    );
    set(notebookAtom, (state) => ({
      ...state,
      history: [...state.history, { type: "delete", cells }],
      scrollKey,
    }));
    return true;
  },
);

/** Undo the last deletion or move. */
export const undoDeleteCellAtom = atom(null, (get, set): void => {
  const last = get(notebookAtom).history.at(-1);
  if (last === undefined) {
    return;
  }
  if (last.type === "move") {
    set(notebookAtom, (state) => ({
      ...state,
      history: state.history.slice(0, -1),
    }));
    placeCells(get, set, last.cellIds, last.placements);
    focusWhenMounted(set, last.cellIds[0]);
    return;
  }
  const model = modelOf(get);
  const before = documentOf(get);
  set(model.editAtom, (tx) => {
    // Each cell anchors to the one before it, restored just before it. An
    // anchor another client has removed since falls back to the end.
    const restored = new Set<string>();
    for (const { cell, placement } of last.cells) {
      const anchor = placement.after ?? placement.before;
      const anchored =
        anchor === undefined ||
        before.cells.has(anchor) ||
        restored.has(anchor);
      tx.createCell(cell, anchored ? placement : {});
      restored.add(cell.id);
    }
  });
  // The editors take their history back when they mount.
  set(restoredEditorStatesAtom, (states) => {
    const next = new Map(states);
    for (const { cell, serializedEditorState } of last.cells) {
      if (serializedEditorState !== null) {
        next.set(cell.id, serializedEditorState);
      }
    }
    return next;
  });
  set(notebookAtom, (state) => ({
    ...state,
    history: state.history.slice(0, -1),
    scrollKey: last.cells[0].cell.id,
  }));
});

function bindCellActions(store: JotaiStore) {
  const bind =
    <Value, Args extends unknown[], Result>(
      atom: WritableAtom<Value, Args, Result>,
    ) =>
    (...args: Args) =>
      store.set(atom, ...args);

  const {
    addLogs: _addLogs,
    reconcileDocument: _reconcileDocument,
    resetCellRuntimes: _resetCellRuntimes,
    ...operations
  } = getNotebookActionsForStore(store);

  return {
    ...operations,
    createCell: bind(createCellAtom),
    moveToNextCell: bind(moveToNextCellAtom),
    addSetupCell: bind(addSetupCellAtom),
    addOrAppendSetupCell: bind(addOrAppendSetupCellAtom),
    deleteCells: bind(deleteCellsAtom),
    undoDeleteCell: bind(undoDeleteCellAtom),
    focusCell: bind(focusCellAtom),
    focusTopCell: bind(focusTopCellAtom),
    focusBottomCell: bind(focusBottomCellAtom),
    collapseCell: bind(collapseCellAtom),
    expandCell: bind(expandCellAtom),
    collapseAllCells: bind(collapseAllCellsAtom),
    expandAllCells: bind(expandAllCellsAtom),
    clearCellOutput: bind(clearCellOutputAtom),
    clearCellConsoleOutput: bind(clearCellConsoleOutputAtom),
    clearAllCellOutputs: bind(clearAllCellOutputsAtom),
    showCellIfHidden: bind(showCellIfHiddenAtom),
    moveCell: bind(moveCellAtom),
    moveCellToIndex: bind(moveCellToIndexAtom),
    moveCellsRelativeTo: bind(moveCellsRelativeToAtom),
    dropCellOverCell: bind(dropCellOverCellAtom),
    dropCellOverColumn: bind(dropCellOverColumnAtom),
    sendToTop: bind(sendToTopAtom),
    sendToBottom: bind(sendToBottomAtom),
    addColumn: bind(addColumnAtom),
    addColumnBreakpoint: bind(addColumnBreakpointAtom),
    deleteColumn: bind(deleteColumnAtom),
    mergeAllColumns: bind(mergeAllColumnsAtom),
    compactColumns: bind(compactColumnsAtom),
    moveColumn: bind(moveColumnAtom),
    setCellCode: bind(setCellCodeAtom),
    splitCell: bind(splitCellAtom),
    undoSplitCell: bind(undoSplitCellAtom),
  };
}

export type CellActions = ReturnType<typeof bindCellActions>;
const actionsByStore = new WeakMap<JotaiStore, CellActions>();

/** Notebook operations shared by components using the same store. */
export function useCellActions(): CellActions {
  const store = useStore();
  let actions = actionsByStore.get(store);
  if (!actions) {
    actions = bindCellActions(store);
    actionsByStore.set(store, actions);
  }
  return actions;
}

/** Scroll to the first cell that is currently running. */
export function notebookScrollToRunning() {
  const running = new Set(
    runningCellIds(store.get(cellExecutionInputsAtom).executions),
  );
  const cellId = store.get(notebookAtom).cellIds.find((id) => running.has(id));
  if (!cellId) {
    return;
  }
  scrollAndHighlightCell(cellId, "focus");
}
