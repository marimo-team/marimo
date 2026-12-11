/* Copyright 2026 Marimo. All rights reserved. */
import { getCellActions } from "../actions";
import {
  notebookAtom,
  logsAtom,
  resetCellRuntimesAtom,
  runtimesAtom,
} from "../cells";
import { seedEditor } from "@/__mocks__/editor";

import { createStore } from "jotai";

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { MockNotebook } from "@/__mocks__/notebook";
import { cellId } from "@/__tests__/branded";

import { LOG_CHUNK_SIZE } from "../cell-log-chunks";
import type { CellLog } from "../logs";
import { SCRATCH_CELL_ID } from "@/core/cells/ids";
import { foldAllBulk, unfoldAllBulk } from "@/core/codemirror/editing/commands";

import { exportedForTesting, renderedNotebookCellsAtom } from "../cells";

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

describe("editor actions", () => {
  let store: ReturnType<typeof createStore>;
  let actions: ReturnType<typeof getCellActions>;
  const firstCellId = cellId("first");
  beforeEach(() => {
    store = createStore();
    seedEditor(
      store,
      MockNotebook.notebookState({
        cells: { [firstCellId]: { code: "x" } },
      }),
    );
    actions = getCellActions(store);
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
    const previous = store.get(logsAtom);
    actions.addLogs({ logs: [] });
    expect(store.get(logsAtom)).toBe(previous);
    actions.addLogs({ logs: logs.slice(LOG_CHUNK_SIZE + 1, -1) });
    actions.addLogs({ logs: logs.slice(-1) });
    const appended = store.get(logsAtom);
    expect(appended[0]).toBe(previous[0]);
    expect(previous.flat()).toEqual(logs.slice(0, LOG_CHUNK_SIZE + 1));
    expect(appended.flat()).toEqual(logs);
    actions.resetCellRuntimes(false);
    expect(store.get(logsAtom)).toBe(appended);
    actions.clearLogs();
    expect(store.get(logsAtom)).toEqual([]);
    actions.addLogs({ logs: logs.slice(-1) });
    expect(store.get(logsAtom).flat()).toEqual(logs.slice(-1));
    expect(appended.flat()).toEqual(logs);
  });
});

it("keeps layout cells stable when only a notebook log changes", () => {
  const store = createStore();
  const id = cellId("cell1");
  const notebook = MockNotebook.notebookState({ cells: { [id]: {} } });
  seedEditor(store, notebook);
  const cells = store.get(renderedNotebookCellsAtom);
  expect(cells.map((cell) => cell.id)).toEqual([id]);

  store.set(notebookAtom, (state) => ({
    ...state,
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
  }));
  expect(store.get(renderedNotebookCellsAtom)).toBe(cells);
});

describe("createTracebackInfoAtom", () => {
  const store = createStore();

  it("returns undefined when cell has no errors", async () => {
    seedEditor(
      store,
      MockNotebook.notebookState({
        cells: {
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
    seedEditor(
      store,
      MockNotebook.notebookState({
        cells: { [cellId("cell1")]: { code: "x = 1" } },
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
    seedEditor(
      store,
      MockNotebook.notebookState({
        cells: { [cellId("cell1")]: { code: "x = 1" } },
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
    seedEditor(
      store,
      MockNotebook.notebookState({
        cells: { [cellId("cell1")]: { code: "x = 1" } },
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
    seedEditor(
      store,
      MockNotebook.notebookState({
        cells: { [cellId("cell1")]: { code: "x = 1" } },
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
      cells: {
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
    const store = createStore();
    seedEditor(store, hydratedState());
    store.set(resetCellRuntimesAtom);
    const runtimes = store.get(runtimesAtom);

    expect(runtimes[CELL_B].embeddedConsole).toEqual([]);
  });

  it("resetCellRuntimes starts the scratch cell over too", () => {
    const state = MockNotebook.notebookState({
      cells: { [CELL_A]: { id: CELL_A, code: "1" } },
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
    const store = createStore();
    seedEditor(store, state);
    store.set(resetCellRuntimesAtom);
    const runtimes = store.get(runtimesAtom);

    expect(runtimes[SCRATCH_CELL_ID].embeddedConsole).toEqual([]);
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
      const store = createStore();
      seedEditor(store, hydratedState());
      store.set(resetCellRuntimesAtom);
      const runtimes = store.get(runtimesAtom);

      expect(runtimes[CELL_B].embeddedConsole[0]).toMatchObject({
        data: "hydrated-B-stdout",
      });
    });

    it("starts cells with no prior runtime over", () => {
      const state = MockNotebook.notebookState({
        cells: { [CELL_A]: { id: CELL_A, code: "1" } },
      });
      const store = createStore();
      seedEditor(store, state);
      store.set(resetCellRuntimesAtom);
      const runtimes = store.get(runtimesAtom);

      expect(runtimes[CELL_A].embeddedConsole).toEqual([]);
    });
  });
});
