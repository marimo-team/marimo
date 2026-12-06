/* Copyright 2026 Marimo. All rights reserved. */

import { defaultUserConfig } from "@/core/config/config-schema";

import { python } from "@codemirror/lang-python";
import { EditorState } from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import { createStore } from "jotai";
import { createRef } from "react";
import {
  afterAll,
  beforeAll,
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  vi,
} from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { MockNotebook } from "@/__mocks__/notebook";
import { cellId } from "@/__tests__/branded";
import type { CellHandle } from "@/components/editor/notebook-cell";
import { LOG_CHUNK_SIZE } from "../cell-log-chunks";
import type { CellLog } from "../logs";
import { CellId, SCRATCH_CELL_ID } from "@/core/cells/ids";
import { foldAllBulk, unfoldAllBulk } from "@/core/codemirror/editing/commands";
import { adaptiveLanguageConfiguration } from "@/core/codemirror/language/extension";
import { OverridingHotkeyProvider } from "@/core/hotkeys/hotkeys";
import type { CellConfig } from "@/core/network/types";
import {
  exportedForTesting,
  type NotebookState,
  notebookAtom,
  renderedNotebookCellsAtom,
} from "../cells";
import {
  type CellData,
  createCell,
  createCellConfig,
  createCellRuntimeState,
} from "../types";

vi.mock("@/core/codemirror/editing/commands", () => ({
  foldAllBulk: vi.fn(),
  unfoldAllBulk: vi.fn(),
}));
vi.mock("@/core/wasm/utils", () => ({
  isWasm: vi.fn(() => false),
}));
vi.mock("../scrollCellIntoView", async (importOriginal) => {
  const actual = await importOriginal();
  return {
    // oxlint-disable-next-line typescript/no-explicit-any
    ...(actual as any),
    scrollToTop: vi.fn(),
    scrollToBottom: vi.fn(),
    focusAndScrollCellIntoView: vi.fn(),
  };
});

const { initialNotebookState, reducer, createActions } = exportedForTesting;

function formatCells(notebook: NotebookState) {
  const { cellIds, cellData } = notebook;
  const wrap = (text: string) => {
    return `\n${text}\n`;
  };

  const printCell = (cell: CellData) => {
    return `[${cell.id}] '${cell.code}'`;
  };
  const printCells = (cellsId: CellId[]) => {
    const cells = cellsId.map((cellId) => cellData[cellId]);
    return cells.map((cell) => printCell(cell)).join("\n\n");
  };
  return wrap(printCells(cellIds));
}

function createEditor(content: string) {
  const state = EditorState.create({
    doc: content,
    extensions: [
      python(),
      adaptiveLanguageConfiguration({
        cellId: cellId("cell1"),
        completionConfig: {
          ...defaultUserConfig().completion,
          activate_on_typing: true,
          signature_hint_on_typing: false,
          copilot: false,
        },
        hotkeys: new OverridingHotkeyProvider({}),
        placeholderType: "marimo-import",
        lspConfig: { ...defaultUserConfig().language_servers },
      }),
    ],
  });

  const view = new EditorView({
    state,
    parent: document.body,
  });

  return view;
}

describe("cell reducer", () => {
  let state: NotebookState;
  let firstCellId: CellId;

  const mountEditors = () => {
    for (const [cellIdString, handle] of Object.entries(state.cellHandles)) {
      // @ts-expect-error - Typescript Object.entries doesn't know that keys are CellId
      const cid: CellId = cellIdString;
      if (!handle.current) {
        const view = createEditor(state.cellData[cid].code);
        const handle: CellHandle = {
          editorView: view,
        };
        state.cellHandles[cid] = { current: handle };
      }
    }
  };
  const actions = createActions((action) => {
    state = reducer(state, action);
    mountEditors();
  });

  /** Put a cell into the notebook the way the document would. */
  function seedCell({
    cellId,
    before,
    code = "",
    name,
    config,
    newCellId,
    hideCode,
    autoFocus = true,
  }: {
    cellId: CellId | "__end__";
    before: boolean;
    code?: string;
    name?: string;
    config?: CellConfig;
    newCellId?: CellId;
    hideCode?: boolean;
    autoFocus?: boolean;
  }): CellId {
    const cellIndex =
      cellId === "__end__"
        ? state.cellIds.length
        : state.cellIds.indexOf(cellId);
    const id = newCellId ?? CellId.create();
    const cellIds = [...state.cellIds];
    cellIds.splice(before ? cellIndex : cellIndex + 1, 0, id);
    state = {
      ...state,
      cellIds,
      cellData: {
        ...state.cellData,
        [id]: createCell({
          id,
          code,
          name,
          config: createCellConfig({
            ...config,
            ...(hideCode != null && { hide_code: hideCode }),
          }),
        }),
      },
      cellRuntime: { ...state.cellRuntime, [id]: createCellRuntimeState() },
      cellHandles: { ...state.cellHandles, [id]: createRef() },
      scrollKey: autoFocus ? id : null,
    };
    mountEditors();
    return id;
  }

  /** Edit a cell's code as the document delivers it. */
  function editCode(cellId: CellId, code: string) {
    const cells = state.cellIds.map((id) => {
      const cell = state.cellData[id];
      return {
        id,
        code: id === cellId ? code : cell.code,
        name: cell.name,
        config: {
          column: cell.config.column ?? null,
          disabled: cell.config.disabled ?? false,
          hide_code: cell.config.hide_code ?? false,
          expand_output: cell.config.expand_output ?? false,
        },
      };
    });
    actions.reconcileDocument({
      order: state.cellIds,
      cells: new Map(cells.map((cell) => [cell.id, cell])),
    });
  }

  let i = 0;
  const originalCreate = CellId.create.bind(CellId);

  beforeAll(() => {
    CellId.create = () => {
      return cellId(`${i++}`);
    };
  });

  beforeEach(() => {
    i = 0;

    state = initialNotebookState();
    seedCell({ cellId: "__end__", before: false });
    firstCellId = state.cellIds[0];
  });

  afterAll(() => {
    CellId.create = originalCreate;
  });

  it("can update a cell", () => {
    editCode(firstCellId, "import numpy as np");
    expect(formatCells(state)).toMatchInlineSnapshot(`
      "
      [0] 'import numpy as np'
      "
    `);
  });

  it("can fold and unfold all cells", () => {
    actions.foldAll();
    expect(foldAllBulk).toHaveBeenCalled();

    actions.unfoldAll();
    expect(unfoldAllBulk).toHaveBeenCalled();
  });

  it("retains ordered log batches across appends and runtime resets until cleared", () => {
    const logs = Array.from(
      { length: 3 * LOG_CHUNK_SIZE + 2 },
      (_, i): CellLog => ({
        level: i % 2 === 0 ? "stdout" : "stderr",
        message: String(i),
        timestamp: i,
        source: { type: "cell", cellId: firstCellId },
      }),
    );
    actions.addLogs({ logs: logs.slice(0, LOG_CHUNK_SIZE + 1) });
    const previous = state;
    actions.addLogs({ logs: [] });
    expect(state).toBe(previous);
    actions.addLogs({ logs: logs.slice(LOG_CHUNK_SIZE + 1, -1) });
    actions.addLogs({ logs: logs.slice(-1) });
    const appended = state.cellLogs;
    expect(appended[0]).toBe(previous.cellLogs[0]);
    expect(previous.cellLogs.flat()).toEqual(logs.slice(0, LOG_CHUNK_SIZE + 1));
    expect(appended.flat()).toEqual(logs);
    actions.resetCellRuntimes(false);
    expect(state.cellLogs).toBe(appended);
    actions.clearLogs();
    expect(state.cellLogs).toEqual([]);
    actions.addLogs({ logs: logs.slice(-1) });
    expect(state.cellLogs.flat()).toEqual(logs.slice(-1));
    expect(appended.flat()).toEqual(logs);
  });

  describe("releaseCellAtoms", () => {
    it("atom families cache atoms until explicitly removed", () => {
      const { cellDataAtom, cellRuntimeAtom, cellHandleAtom } =
        exportedForTesting;

      seedCell({ cellId: firstCellId, before: false });
      const newCellId = state.cellIds[1];

      const dataAtom1 = cellDataAtom(newCellId);
      const runtimeAtom1 = cellRuntimeAtom(newCellId);
      const handleAtom1 = cellHandleAtom(newCellId);

      // accesses return cached atoms (same reference)
      const dataAtom2 = cellDataAtom(newCellId);
      const runtimeAtom2 = cellRuntimeAtom(newCellId);
      const handleAtom2 = cellHandleAtom(newCellId);

      expect(dataAtom2).toBe(dataAtom1);
      expect(runtimeAtom2).toBe(runtimeAtom1);
      expect(handleAtom2).toBe(handleAtom1);
    });
  });
});

it("keeps layout cells stable when only a notebook log changes", () => {
  const store = createStore();
  const id = cellId("cell1");
  const notebook = MockNotebook.notebookState({ cellData: { [id]: {} } });
  store.set(notebookAtom, notebook);
  const cells = store.get(renderedNotebookCellsAtom);
  expect(cells.map((cell) => cell.id)).toEqual([id]);

  store.set(notebookAtom, {
    ...notebook,
    cellLogs: [
      [
        {
          level: "stderr",
          message: "log",
          timestamp: 0,
          source: { type: "cell", cellId: id },
        },
      ],
    ],
  });
  expect(store.get(renderedNotebookCellsAtom)).toBe(cells);
});

describe("createTracebackInfoAtom", () => {
  const store = createStore();

  it("returns undefined when cell has no errors", async () => {
    store.set(
      notebookAtom,
      MockNotebook.notebookState({
        cellData: {
          [cellId("cell1")]: {
            id: cellId("cell1"),
            name: "cell1",
            code: "",
          },
        },
      }),
    );

    const tracebackAtom = exportedForTesting.createTracebackInfoAtom(
      cellId("cell1"),
    );
    const traceback = store.get(tracebackAtom);

    expect(traceback).toBeUndefined();
  });

  it("extracts the line of a syntax error the host reports", () => {
    store.set(
      notebookAtom,
      MockNotebook.notebookState({
        cellData: { [cellId("cell1")]: { code: "x = 1" } },
      }),
    );
    MockExecutions.seed(store, [
      MockExecutions.failed(cellId("cell1"), {
        kind: "invalid-syntax",
        message: "Syntax error",
        range: {
          start: { line: 4, character: 0 },
          end: { line: 4, character: 0 },
        },
      }),
    ]);

    const tracebackAtom = exportedForTesting.createTracebackInfoAtom(
      cellId("cell1"),
    );
    const traceback = store.get(tracebackAtom);

    expect(traceback).toEqual([
      { kind: "cell", cellId: cellId("cell1"), lineNumber: 5 },
    ]);
  });

  it("ignores a syntax error without a range", () => {
    store.set(
      notebookAtom,
      MockNotebook.notebookState({
        cellData: { [cellId("cell1")]: { code: "x = 1" } },
      }),
    );
    MockExecutions.seed(store, [
      MockExecutions.failed(cellId("cell1"), {
        kind: "invalid-syntax",
        message: "Syntax error",
      }),
    ]);

    const tracebackAtom = exportedForTesting.createTracebackInfoAtom(
      cellId("cell1"),
    );

    expect(store.get(tracebackAtom)).toBeUndefined();
  });

  it("returns undefined when cell is queued", async () => {
    store.set(
      notebookAtom,
      MockNotebook.notebookState({
        cellData: { [cellId("cell1")]: { code: "x = 1" } },
      }),
    );
    MockExecutions.seed(store, [MockExecutions.queued(cellId("cell1"))]);

    const tracebackAtom = exportedForTesting.createTracebackInfoAtom(
      cellId("cell1"),
    );
    const traceback = store.get(tracebackAtom);

    expect(traceback).toBeUndefined();
  });

  it("returns undefined when cell is running", () => {
    store.set(
      notebookAtom,
      MockNotebook.notebookState({
        cellData: { [cellId("cell1")]: { code: "x = 1" } },
      }),
    );
    MockExecutions.seed(store, [MockExecutions.running(cellId("cell1"))]);

    const tracebackAtom = exportedForTesting.createTracebackInfoAtom(
      cellId("cell1"),
    );
    const traceback = store.get(tracebackAtom);

    expect(traceback).toBeUndefined();
  });
});

describe("kernel-ready", () => {
  const CELL_A = cellId("A");
  const CELL_B = cellId("B");

  const hydratedState = () =>
    MockNotebook.notebookState({
      cellData: {
        [CELL_A]: { id: CELL_A, code: "1" },
        [CELL_B]: { id: CELL_B, code: "2" },
      },
      cellRuntime: {
        [CELL_B]: {
          embeddedConsole: [
            {
              channel: "stdout",
              mimetype: "text/plain",
              data: "hydrated-B-stdout",
              timestamp: 0,
            },
          ],
        },
      },
    });

  it("resetCellRuntimes starts every cell's runtime over", () => {
    const next = exportedForTesting.reducer(hydratedState(), {
      type: "resetCellRuntimes",
      payload: undefined,
    });

    expect(next.cellRuntime[CELL_B].embeddedConsole).toEqual([]);
  });

  it("resetCellRuntimes starts the scratch cell over too", () => {
    const state = MockNotebook.notebookState({
      cellData: { [CELL_A]: { id: CELL_A, code: "1" } },
      cellRuntime: {
        [SCRATCH_CELL_ID]: {
          embeddedConsole: [
            {
              channel: "stdout",
              mimetype: "text/plain",
              data: "scratch",
              timestamp: 0,
            },
          ],
        },
      },
    });
    const next = exportedForTesting.reducer(state, {
      type: "resetCellRuntimes",
      payload: undefined,
    });

    expect(next.cellRuntime[SCRATCH_CELL_ID].embeddedConsole).toEqual([]);
  });

  describe("resetCellRuntimes in WASM", () => {
    beforeEach(async () => {
      const { isWasm } = await import("@/core/wasm/utils");
      vi.mocked(isWasm).mockReturnValue(true);
    });

    afterEach(async () => {
      const { isWasm } = await import("@/core/wasm/utils");
      vi.mocked(isWasm).mockReturnValue(false);
    });

    it("keeps hydrated console output and starts the rest over", () => {
      const next = exportedForTesting.reducer(hydratedState(), {
        type: "resetCellRuntimes",
        payload: undefined,
      });

      expect(next.cellRuntime[CELL_B].embeddedConsole[0]).toMatchObject({
        data: "hydrated-B-stdout",
      });
    });

    it("starts cells with no prior runtime over", () => {
      const state = MockNotebook.notebookState({
        cellData: { [CELL_A]: { id: CELL_A, code: "1" } },
      });
      const next = exportedForTesting.reducer(state, {
        type: "resetCellRuntimes",
        payload: undefined,
      });

      expect(next.cellRuntime[CELL_A].embeddedConsole).toEqual([]);
    });
  });
});
