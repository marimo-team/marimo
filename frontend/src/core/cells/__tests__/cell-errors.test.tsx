/* Copyright 2026 Marimo. All rights reserved. */
import { getNotebookActionsForStore } from "../cells";
import { showFixtureDocument } from "@/__mocks__/editor";

import { act, render, screen } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import { Profiler } from "react";
import { describe, expect, it, onTestFinished, vi } from "vitest";
import { mockAnimationFrames } from "@/__mocks__/animation-frames";
import { type ExecutionEntries, MockExecutions } from "@/__mocks__/executions";
import { MockNotebook } from "@/__mocks__/notebook";
import { cellId } from "@/__tests__/branded";
import { createRenderTracker } from "@/__tests__/render-tracker";
import { cellOutputAtom, clearCellOutputs } from "@/core/executions";
import {
  cell,
  document as documentOf,
  withCells,
} from "@/core/notebook/document/__tests__/fixtures";
import { createReplicaFrame } from "@/core/notebook/replica";
import { activeNotebookFrameAtom } from "@/core/session/active-notebook";
import { cellErrorCount, cellErrorsAtom, useCellErrors } from "../cells";

const first = cellId("c1");
const second = cellId("c2");
const third = cellId("c3");
const firstError = MockExecutions.failed(first);
const secondError = MockExecutions.failed(second);
const ancestorError = MockExecutions.completed(second, {
  kind: "skipped",
  reason: "upstream-stopped",
  message: "The upstream cell stopped",
  related: [{ cell_id: first, range: null, message: "Stopped here" }],
});

function setup(size: number, ...entries: ExecutionEntries) {
  const store = createStore();

  const order = Array.from({ length: size }, (_, i) => cellId(`c${i + 1}`));
  const confirmed = withCells(
    documentOf(),
    Object.fromEntries(order.map((id) => [id, cell(id, "pass", { name: id })])),
  );
  const cells = new Map(confirmed.cells);
  showFixtureDocument(store, { order, cells });
  const replica = MockExecutions.seed(store, entries, null, confirmed);
  const receive = (records: ExecutionEntries) => {
    const next = MockExecutions.inputs(records);
    store.set(replica.executionsAtom, next.executions);
    store.set(replica.resultsAtom, next.results);
  };
  return { store, order, cells, replica, receive };
}

function ErrorNames() {
  const names = useCellErrors().map((error) => error.cellName);
  return <output>{names.join(", ")}</output>;
}

describe("cellErrorsAtom", () => {
  it.each([5, 500])("skips unrelated updates with %i cells", (size) => {
    const { store, order, cells, replica, receive } = setup(size, firstError);
    const advanceFrame = mockAnimationFrames();
    const lifetime = new AbortController();
    onTestFinished(() => lifetime.abort());
    store.set(
      activeNotebookFrameAtom,
      createReplicaFrame(store, replica, { signal: lifetime.signal }),
    );
    const read = vi.spyOn(cellErrorsAtom, "read");
    onTestFinished(() => read.mockRestore());
    const renders = createRenderTracker();
    render(
      <Provider store={store}>
        <Profiler id="errors" onRender={renders.onRender}>
          <ErrorNames />
        </Profiler>
      </Provider>,
    );
    const before = store.get(cellErrorsAtom);
    renders.reset();
    read.mockClear();

    act(() => {
      getNotebookActionsForStore(store).startCellConsole({ cellId: second });
      cells.set(first, cell(first, "fixed()", { name: first }));
      cells.set(second, cell(second, "pass", { name: "renamed" }));
      showFixtureDocument(store, { order, cells });
    });
    act(() => {
      receive([
        firstError,
        MockExecutions.shown(second, { mimetype: "text/plain", data: "42" }),
      ]);
      advanceFrame();
    });
    expect(store.get(cellOutputAtom(second))?.data).toBe("42");
    act(() => {
      receive([firstError, ancestorError]);
      advanceFrame();
    });
    expect(store.get(cellOutputAtom(second))?.data).toEqual([
      expect.objectContaining({ type: "ancestor-stopped" }),
    ]);
    expect(read).not.toHaveBeenCalled();
    expect(renders.counts()).toEqual({});
    expect(store.get(cellErrorsAtom)).toBe(before);

    act(() => {
      receive([firstError, secondError]);
      advanceFrame();
    });
    expect(read).toHaveBeenCalledOnce();
    expect(renders.counts()).toEqual({ errors: 1 });
    expect(screen.getByRole("status").textContent).toBe("c1, renamed");
  });

  it("tracks order, names, clear, and cell lifetime within each store", () => {
    const { store, cells, order } = setup(3, firstError, secondError);
    const other = setup(2, firstError).store;
    const otherErrors = other.get(cellErrorsAtom);
    const names = () =>
      store.get(cellErrorsAtom).map((error) => error.cellName);
    expect(names()).toEqual([first, second]);

    cells.set(first, cell(first, "pass", { name: "renamed" }));
    showFixtureDocument(store, { order, cells });
    expect(names()).toEqual(["renamed", second]);
    const before = store.get(cellErrorsAtom);
    showFixtureDocument(store, { order: [third, first, second], cells });
    expect(store.get(cellErrorsAtom)).toBe(before);
    showFixtureDocument(store, { order: [third, second, first], cells });
    expect(names()).toEqual([second, "renamed"]);
    clearCellOutputs(store, [second]);
    expect(store.get(cellErrorCount)).toBe(1);
    cells.delete(first);
    showFixtureDocument(store, { order: [third, second], cells });
    expect(names()).toEqual([]);

    cells.set(first, cell(first, "pass", { name: "restored" }));
    showFixtureDocument(store, { order, cells });
    expect(names()).toEqual(["restored"]);
    expect(other.get(cellErrorsAtom)).toBe(otherErrors);
    expect(otherErrors.map((error) => error.cellName)).toEqual([first]);
  });

  it("keeps actionable errors in a mixed output", () => {
    const { store } = setup(2);
    const actionable = [
      MockNotebook.errors.exception("Division by zero"),
      MockNotebook.errors.syntax("Invalid syntax"),
    ];
    const output = {
      channel: "marimo-error",
      mimetype: "application/vnd.marimo+error",
      timestamp: 1,
      data: [
        ...actionable,
        {
          type: "ancestor-stopped",
          raising_cell: second,
          msg: "Upstream stop",
        },
      ],
    } as const;
    const read = vi
      .spyOn(cellOutputAtom(first), "read")
      .mockReturnValue(output);
    onTestFinished(() => read.mockRestore());
    expect(store.get(cellErrorsAtom)[0]?.output.data).toEqual(actionable);
    expect(store.get(cellErrorCount)).toBe(1);
  });
});
