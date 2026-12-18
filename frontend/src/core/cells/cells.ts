/* Copyright 2026 Marimo. All rights reserved. */

import type { EditorView } from "@codemirror/view";
import type * as Protocol from "@marimo-team/client/protocol";
import { dequal } from "dequal";
import { type Atom, atom, type Getter, useAtomValue } from "jotai";
import { atomFamily, selectAtom } from "jotai/utils";
import type { CellHandle } from "@/components/editor/notebook-cell";
import type { EditableDocument, Placement } from "@/core/notebook/document";
import {
  frameCellExecutionInputsAtom,
  cellExecutionView,
  executionSource,
  frameCellFreshnessAtom,
  cellOutlineAtom,
  cellOutputAtom,
  releaseCellOutputAtoms,
} from "@/core/executions";
import type { CellColumnId } from "./layout";
import { arrayShallowEquals } from "@/utils/arrays";
import { Functions } from "@/utils/functions";
import { Objects } from "@/utils/objects";
import { invariant } from "@/utils/invariant";
import { Logger } from "@/utils/Logger";
import { extractAllTracebackInfo, type TracebackInfo } from "@/utils/traceback";
import type { ReducerWithoutAction } from "react";
import { createReducerAndAtoms } from "../../utils/createReducer";
import { selectCell } from "@/core/notebook/document";
import { foldAllBulk, unfoldAllBulk } from "../codemirror/editing/commands";
import { editorMountScheduler } from "../codemirror/editor-mount-scheduler";
import type { SerializedEditorState } from "../codemirror/types";
import {
  editableDocumentAtom,
  activeNotebookFrameAtom,
} from "../session/active-notebook";
import { isErrorMime } from "../mime";
import { createDeepEqualAtom, store } from "../state/jotai";
import { isWasm } from "../wasm/utils";
import {
  type CommandOutputMessage,
  updateCommandConsole,
} from "./command-console";
import { createKeyedAtomHook } from "@/core/state/create-keyed-atom-hook";
import { consoleExecution, consoleView } from "./execution-console";
import { type CellId, SCRATCH_CELL_ID } from "./ids";
import { appendCellLogs, type CellLogChunks } from "./cell-log-chunks";
import { type CellLog, getCellLogsForMessage } from "./logs";
import type { NotebookOutlineItem, Outline } from "./outline";
import {
  type CellRuntimeState,
  createCellRuntimeState,
  type RuntimeCell,
} from "./types";
import {
  disabledCellIds,
  enabledCellIds,
  getUndoLabel,
  notebookRunReason,
} from "./utils";

/** A deleted cell as it was, with where it went in the document. */
export interface DeletedCell {
  cell: Protocol.CellInputOutput;
  placement: Placement;
  /** The editor's state at deletion, so undo brings its history back. */
  serializedEditorState: SerializedEditorState | null;
}

/**
 * History entry for undoing one deletion, of one or more cells.
 */
export interface UndoDeleteEntry {
  type: "delete";
  /** In document order. Each cell is placed after the one before it. */
  cells: DeletedCell[];
}

/**
 * History entry for undoing a cut-paste (move).
 */
export interface UndoMoveEntry {
  type: "move";
  cellIds: CellId[];
  placements: Array<{ columnId: CellColumnId; index: number }>;
}

export type HistoryEntry = UndoDeleteEntry | UndoMoveEntry;

const EMPTY_CELLS: EditableDocument["cells"] = new Map();
const EMPTY_ORDER: CellId[] = [];

const documentOrderAtom = selectAtom(
  editableDocumentAtom,
  (document) => document?.order ?? EMPTY_ORDER,
  arrayShallowEquals,
);
export const cellIdsAtom = atom((get) => {
  const order = get(documentOrderAtom);
  return [...order];
});
export const documentCellAtom = atomFamily((id: CellId) =>
  selectCell(editableDocumentAtom, id),
);

interface ConsoleState {
  cellRuntime: Record<CellId, CellRuntimeState>;
  cellLogs: CellLogChunks;
}

export const {
  reducer: notebookReducer,
  getActionsForStore: getNotebookActionsForStore,
  valueAtom: notebookAtom,
} = createReducerAndAtoms(
  (): ConsoleState => ({ cellRuntime: {}, cellLogs: [] }),
  {
    startCellConsole: (state, { cellId }: { cellId: CellId }) =>
      updateCellRuntimeState({
        state,
        cellId,
        cellReducer: (cell) => ({
          ...cell,
          embeddedConsole: [],
          commandConsole: undefined,
          answers: undefined,
          clearedConsoleInputs: undefined,
        }),
      }),
    showCommandOutput: (state, message: CommandOutputMessage) => {
      const { cell_id, entries, replace } = message;
      const next = updateCellRuntimeState({
        state,
        cellId: cell_id,
        cellReducer: (cell) => ({
          ...cell,
          commandConsole: updateCommandConsole(
            cell.commandConsole,
            message,
            cell.clearedCommandIds?.[message.op],
          ),
        }),
      });
      // The debugger transcript belongs only to the editor that can see it.
      return replace || message.op === "pdb-output"
        ? next
        : {
            ...next,
            cellLogs: appendCellLogs(
              next.cellLogs,
              getCellLogsForMessage({ cell_id, console: entries }),
            ),
          };
    },
    hideConsoleInputs: (
      state,
      {
        cellId,
        executionId,
        inputIds,
      }: { cellId: CellId; executionId: string; inputIds: string[] },
    ) => {
      const ids = new Set(inputIds);
      return updateCellRuntimeState({
        state,
        cellId,
        cellReducer: (cell) => ({
          ...cell,
          clearedConsoleInputs: { executionId, ids },
        }),
      });
    },
    clearDebuggerOutput: (state) => {
      const cellRuntime = { ...state.cellRuntime };
      for (const cellId of Object.keys(cellRuntime) as CellId[]) {
        const cell = cellRuntime[cellId];
        if (
          cell.commandConsole?.entries.some(
            (entry) => entry.source === "pdb-output",
          )
        ) {
          cellRuntime[cellId] = {
            ...cell,
            commandConsole: updateCommandConsole(cell.commandConsole, {
              op: "pdb-output",
              cell_id: cellId,
              entries: [],
              replace: true,
            }),
          };
        }
      }
      return { ...state, cellRuntime };
    },
    addLogs: (state, action: { logs: CellLog[] }) => {
      if (action.logs.length === 0) {
        return state;
      }
      return {
        ...state,
        cellLogs: appendCellLogs(state.cellLogs, action.logs),
      };
    },
    setStdinResponse: (
      state,
      action: { cellId: CellId; response: string; inputId: string },
    ) => {
      const { cellId, response, inputId } = action;
      return updateCellRuntimeState({
        state,
        cellId,
        cellReducer: (cell) => ({
          ...cell,
          answers: new Map(cell.answers).set(inputId, response),
        }),
      });
    },
    clearLogs: (state) => {
      return {
        ...state,
        cellLogs: [],
      };
    },
    clearCellConsole: (
      state,
      action: {
        cellId: CellId;
        clearedConsole?: CellRuntimeState["clearedConsole"];
      },
    ) =>
      updateCellRuntimeState({
        state,
        cellId: action.cellId,
        cellReducer: (cell) => {
          const clearedCommandIds = { ...cell.clearedCommandIds };
          for (const entry of cell.commandConsole?.entries ?? []) {
            if (entry.command_id !== undefined) {
              clearedCommandIds[entry.source] = entry.command_id;
            }
          }
          return {
            ...cell,
            commandConsole: undefined,
            clearedCommandIds,
            clearedConsole: action.clearedConsole,
            embeddedConsole: cell.embeddedConsole.filter(
              (output) =>
                output.channel === "stdin" && output.response === undefined,
            ),
          };
        },
      }),
  },
);

function updateCellRuntimeState({
  state,
  cellId,
  cellReducer,
}: {
  state: ConsoleState;
  cellId: CellId;
  cellReducer: ReducerWithoutAction<CellRuntimeState>;
}) {
  if (!(cellId in state.cellRuntime) && cellId !== SCRATCH_CELL_ID) {
    Logger.warn(`Cell ${cellId} not found in state`);
    return state;
  }

  return {
    ...state,
    cellRuntime: {
      ...state.cellRuntime,
      [cellId]: cellReducer(
        state.cellRuntime[cellId] ?? createCellRuntimeState(),
      ),
    },
  };
}

export const runtimesAtom = atom((get) => get(notebookAtom).cellRuntime);
export const logsAtom = atom((get) => get(notebookAtom).cellLogs);

export const handlesAtom = atom<
  Record<CellId, React.RefObject<CellHandle | null>>
>({});
export const historyAtom = atom<HistoryEntry[]>([]);
export const scrollKeyAtom = atom<CellId | null>(null);

export function readDocumentCells(get: Getter) {
  return {
    cells: get(editableDocumentAtom)?.cells ?? EMPTY_CELLS,
    cellIds: get(cellIdsAtom),
  };
}

/** A point-in-time view for commands that need both document and editor state. */
export function readNotebook(get: Getter) {
  return {
    ...readDocumentCells(get),
    cellRuntime: get(runtimesAtom),
    cellHandles: get(handlesAtom),
    history: get(historyAtom),
    scrollKey: get(scrollKeyAtom),
    cellLogs: get(logsAtom),
  };
}
export type NotebookState = ReturnType<typeof readNotebook>;

export const resetEditorAtom = atom(null, (get, set) => {
  // A reconnect may keep showing the same cells. Their mounted refs remain valid.
  const visible = new Set([...get(cellIdsAtom), SCRATCH_CELL_ID]);
  const handles = Objects.filter(get(handlesAtom), (_, id) => {
    if (visible.has(id)) {
      return true;
    }
    releaseCellAtoms(id);
    return false;
  });
  set(handlesAtom, handles);
  set(notebookAtom, {
    cellRuntime: Objects.mapValues(handles, () => createCellRuntimeState()),
    cellLogs: [],
  });
  set(historyAtom, []);
  set(scrollKeyAtom, null);
});

export const addLogs = (payload: { logs: CellLog[] }) =>
  getNotebookActionsForStore(store).addLogs(payload);

export const resetCellRuntimesAtom = atom(
  null,
  (get, set, resumed?: boolean) => {
    const preserveSnapshot = isWasm();
    const previousRuntimes = get(runtimesAtom);
    const cellRuntime = { ...previousRuntimes };
    for (const cellId of [...get(cellIdsAtom), SCRATCH_CELL_ID]) {
      const previous = previousRuntimes[cellId];
      const hasSnapshot =
        preserveSnapshot &&
        previous !== undefined &&
        previous.embeddedConsole.length > 0;
      cellRuntime[cellId] = hasSnapshot
        ? previous
        : createCellRuntimeState({
            clearedConsole: resumed ? previous?.clearedConsole : undefined,
            clearedCommandIds: resumed
              ? previous?.clearedCommandIds
              : undefined,
          });
    }
    set(notebookAtom, (state) => ({ ...state, cellRuntime }));
  },
);
export const foldAllAtom = atom(null, (get) => {
  // A cell without an editor starts unfolded, so folding needs every editor.
  const targets = Object.keys(get(handlesAtom)).map((cellId) =>
    ensureCellEditorView(cellId as CellId, get),
  );
  foldAllBulk(targets);
});
export const unfoldAllAtom = atom(null, (get) => {
  const targets = Object.values(get(handlesAtom)).map(
    (handle) => handle.current?.editorView,
  );
  unfoldAllBulk(targets);
});
export const hasOnlyOneCellAtom = atom((get) => get(cellIdsAtom).length === 1);

export const hasDisabledCellsAtom = atom(
  (get) => disabledCellIds(readDocumentCells(get)).length > 0,
);
export const hasEnabledCellsAtom = atom(
  (get) => enabledCellIds(readDocumentCells(get)).length > 0,
);
export const canUndoDeletesAtom = atom((get) => get(historyAtom).length > 0);

export const undoLabelAtom = atom((get) => getUndoLabel(get(historyAtom)));

export const runReasonAtom = atom((get) =>
  notebookRunReason(
    readDocumentCells(get),
    get(frameCellExecutionInputsAtom),
    get(frameCellFreshnessAtom),
  ),
);

export const needsRunAtom = atom((get) => get(runReasonAtom) !== null);

const cellErrorAtom = atomFamily((cellId: CellId) => {
  const errorOutputAtom = atom((get) => {
    const output = get(cellOutputAtom(cellId));
    if (output === null || !isErrorMime(output.mimetype)) {
      return null;
    }
    invariant(Array.isArray(output.data), "Expected array data");
    const data = output.data.filter(
      (error) => !error.type.includes("ancestor"),
    );
    return data.length > 0 ? { ...output, data } : null;
  });
  const nameAtom = atom((get) => get(documentCellAtom(cellId))?.name);
  return atom((get) => {
    const output = get(errorOutputAtom);
    return output && { output, cellId, cellName: get(nameAtom) };
  });
});

export const cellErrorsAtom = selectAtom(
  atom((get) => get(cellIdsAtom).map((id) => get(cellErrorAtom(id)))),
  (entries) => entries.filter(Boolean),
  arrayShallowEquals,
);

// Layout needs lookup by cell ID. Navigation needs the same headings in document order.
const orderedCellOutlines = selectAtom(
  atom((get) => {
    const entries: [CellId, Outline][] = [];
    for (const cellId of get(cellIdsAtom)) {
      const outline = get(cellOutlineAtom(cellId));
      if (outline && outline.items.length > 0) {
        entries.push([cellId, outline]);
      }
    }
    return entries;
  }),
  Functions.identity,
  dequal,
);

export const cellOutlinesAtom = selectAtom(
  orderedCellOutlines,
  (entries): Partial<Record<CellId, Outline>> => Object.fromEntries(entries),
  dequal,
);

export const notebookOutline = selectAtom(orderedCellOutlines, (entries) => ({
  items: entries.flatMap<NotebookOutlineItem>(([cellId, outline]) =>
    outline.items.map((item) => ({ ...item, cellId })),
  ),
}));

export const cellErrorCount = atom((get) => get(cellErrorsAtom).length);

export const cellIdToNamesMap = createDeepEqualAtom(
  atom((get) => {
    const cellIds = get(cellIdsAtom);
    const names: Record<CellId, string | undefined> = Objects.fromEntries(
      cellIds.map((cellId) => [cellId, get(documentCellAtom(cellId))?.name]),
    );
    return names;
  }),
);

/**
 * React-hook for the array of cell IDs.
 */
export const useCellIds = () => useAtomValue(cellIdsAtom);

/**
 * React-hook for the dictionary of cell names
 */
export const useCellNames = () => useAtomValue(cellIdToNamesMap);

/**
 * React-hook for the array of cell errors.
 */
export const useCellErrors = () => useAtomValue(cellErrorsAtom);

/**
 * React-hook for the cell logs.
 */
export const useCellLogs = () => useAtomValue(logsAtom);

/**
 * React-hook for the notebook scrollKey
 */
export const useScrollKey = () => useAtomValue(scrollKeyAtom);

/// IMPERATIVE GETTERS

/**
 * Get the array of cell IDs.
 */
export const getNotebook = () => readNotebook(store.get);

/**
 * Get the array of cell IDs.
 */
export const getCells = () => store.get(cellIdsAtom);

/**
 * Get the array of cell names
 */
export const getCellNames = () => {
  const { cellIds, cells } = readNotebook(store.get);
  return cellIds.map((id) => cells.get(id)?.name).filter(Boolean);
};

const orderedCellAtoms = atom((get) =>
  get(cellIdsAtom).map((id) => documentCellAtom(id)),
);
export const useDocumentCellAtoms = () => useAtomValue(orderedCellAtoms);
export const hasCellsAtom = atom((get) => get(cellIdsAtom).length > 0);
const EMPTY_RUNTIME = createCellRuntimeState();
export const cellRuntimeAtom = atomFamily((cellId: CellId) => {
  const executionAtom = atom((get) =>
    consoleExecution(get, cellId, get(activeNotebookFrameAtom)),
  );
  const localAtom = atom((get) => get(runtimesAtom)[cellId] ?? EMPTY_RUNTIME);
  const inputs = atom((get) => {
    const execution = get(executionAtom);
    const frame = get(activeNotebookFrameAtom);
    const cells = frame && get(frame.shownDocumentAtom)?.cells;
    return {
      local: get(localAtom),
      execution,
      code: execution && executionSource(execution.record, cells ?? undefined),
    };
  });
  const view = selectAtom(inputs, consoleView);
  return atom((get) => get(view).rendered);
});
export const cellHandleAtom = atomFamily((cellId: CellId) =>
  atom((get) => get(handlesAtom)[cellId]),
);
/**
 * Cleans up atomFamily cache entries for the given cell.
 *
 * Jotai's atomFamily retains a cache of created atoms, which can cause memory leaks
 * if not explicitly removed. This function removes the atoms associated with a specific
 * cellId to free up memory.
 *
 * @param cellId - The cell ID whose atoms should be removed.
 * @see https://jotai.org/docs/utilities/family#caveat-memory-leaks
 */
export function releaseCellAtoms(cellId: CellId) {
  cellErrorAtom.remove(cellId);
  documentCellAtom.remove(cellId);
  cellRuntimeAtom.remove(cellId);
  cellHandleAtom.remove(cellId);
  releaseCellOutputAtoms(cellId);
}

/** Subscribes to reactive updates of the cell's data. */
export const useDocumentCell = createKeyedAtomHook(documentCellAtom);
/** Subscribes to reactive updates of the cell's runtime info. */
export const useCellRuntime = createKeyedAtomHook(cellRuntimeAtom);
/** Subscribes to reactive updates of the cell's handle (e.g. refs or UI bindings). */
export const useCellHandle = createKeyedAtomHook(cellHandleAtom);

/**
 * Get mounted editor views. The document also has the source for unmounted editors.
 */
export const getAllEditorViews = () => {
  const cellIds = store.get(cellIdsAtom);
  const cellHandles = store.get(handlesAtom);
  return cellIds
    .map((cellId) => cellHandles[cellId]?.current?.editorView)
    .filter(Boolean);
};

/** The cell's editor if it has been built; never builds one. */
export const getCellEditorView = (
  cellId: CellId,
  get: Getter = store.get,
): EditorView | undefined => {
  const cellHandles = get(handlesAtom);
  return cellHandles[cellId]?.current?.editorView ?? undefined;
};

/**
 * The cell's editor, built synchronously first if it is still dormant. Use it
 * for explicit user actions that target one cell. A freshly built editor is
 * not attached to the page until React renders, so wait before focusing it.
 */
export const ensureCellEditorView = (
  cellId: CellId,
  get: Getter = store.get,
): EditorView | undefined => {
  editorMountScheduler.promote(cellId);
  return getCellEditorView(cellId, get);
};

/** The document's cells with their runtime state and what each shows. */
export const renderedNotebookCellsAtom = atom((get): RuntimeCell[] =>
  get(cellIdsAtom).flatMap((cellId) => {
    const cell = get(documentCellAtom(cellId));
    return cell
      ? [
          {
            ...cell,
            ...get(cellRuntimeAtom(cellId)),
            output: get(cellOutputAtom(cellId)),
          },
        ]
      : [];
  }),
);

export function createTracebackInfoAtom(
  cellId: CellId,
): Atom<TracebackInfo[] | undefined> {
  //use existing cellRuntimeAtom for intermediate computation
  const cellRuntime = cellRuntimeAtom(cellId);

  return atom((get) => {
    const data = get(cellRuntime);

    if (!data) {
      return undefined;
    }

    const { status } = cellExecutionView(
      get(frameCellExecutionInputsAtom),
      cellId,
    );
    if (status === "queued" || status === "running") {
      return undefined;
    }

    const tracebackInfo: TracebackInfo[] = [];

    // Runtime errors (ZeroDivisionError, etc.)
    const outputs = data.consoleOutputs;
    if (outputs && outputs.length > 0) {
      const firstTraceback = outputs.find(
        (output) => output.mimetype === "application/vnd.marimo+traceback",
      );
      if (firstTraceback) {
        const traceback = firstTraceback.data as string;
        tracebackInfo.push(...extractAllTracebackInfo(traceback));
      }
    }

    // Syntax errors
    const output = get(cellOutputAtom(cellId));
    if (output?.mimetype === "application/vnd.marimo+error") {
      const errors = output.data;
      if (Array.isArray(errors)) {
        for (const error of errors) {
          if (error.type === "syntax" && error.lineno != null) {
            tracebackInfo.push({
              kind: "cell",
              cellId: cellId,
              lineNumber: error.lineno,
            });
          }
          if (error.type === "import-star" && error.lineno != null) {
            tracebackInfo.push({
              kind: "cell",
              cellId: cellId,
              lineNumber: error.lineno,
            });
          }
        }
      }
    }

    return tracebackInfo.length > 0 ? tracebackInfo : undefined;
  });
}

export const exportedForTesting = { createTracebackInfoAtom };
