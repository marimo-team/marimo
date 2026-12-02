/* Copyright 2026 Marimo. All rights reserved. */
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { Profiler } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DocumentWrapper } from "@/__mocks__/document";
import { MockExecutions } from "@/__mocks__/executions";
import { MockRequestClient } from "@/__mocks__/requests";
import { createRenderTracker } from "@/__tests__/render-tracker";
import {
  cell,
  document as documentFixture,
} from "@/core/notebook/document/__tests__/fixtures";
import { cellId } from "@/__tests__/branded";
import { TooltipProvider } from "@/components/ui/tooltip";
import { notebookAtom, useCellIds } from "@/core/cells/cells";
import { editorMountScheduler } from "@/core/codemirror/editor-mount-scheduler";
import { setupNotebook } from "@/core/cells/__tests__/harness";
import { defaultUserConfig } from "@/core/config/config-schema";
import { requestClientAtom } from "@/core/network/requests";
import { invariant } from "@/utils/invariant";
import { Cell } from "../notebook-cell";

const stops: Array<() => void> = [];
beforeEach(() => vi.useFakeTimers());
afterEach(() => {
  act(() => stops.splice(0).forEach((stop) => stop()));
  vi.useRealTimers();
});

async function setup(count: number) {
  const ids = Array.from({ length: count }, (_, i) => cellId(`c${i + 1}`));
  const notebook = setupNotebook(
    stops,
    Object.fromEntries(ids.map((id, i) => [id, cell(id, `x = ${i + 1}`)])),
  );
  const { store, model } = notebook;
  store.set(requestClientAtom, MockRequestClient.create());
  const replica = MockExecutions.seed(store, []);
  const renders = createRenderTracker();
  const userConfig = defaultUserConfig();
  const Cells = () =>
    useCellIds().map((id) => (
      <Profiler key={id} id={id} onRender={renders.onRender}>
        <Cell
          cellId={id}
          theme="light"
          mode="edit"
          userConfig={userConfig}
          showPlaceholder={false}
          canDelete={true}
          canMoveX={false}
          isCollapsed={false}
          collapseCount={0}
        />
      </Profiler>
    ));
  const mounted = render(
    <DocumentWrapper store={store} model={model}>
      <TooltipProvider>
        <Cells />
      </TooltipProvider>
    </DocumentWrapper>,
  );
  stops.unshift(mounted.unmount);
  await act(async () => {
    // Settle delayed console clears before measuring update commits.
    await vi.runOnlyPendingTimersAsync();
  });
  expect(Object.keys(renders.counts())).toEqual(ids);
  renders.reset();
  return { ...notebook, replica, renders };
}

it("shares the hover delay across cells and restores it when the open cell is removed", async () => {
  const { host } = await setup(3);
  const [first, , third] = screen
    .getAllByTestId("cell-tray")
    .map((tray) => within(tray).getByRole("button", { name: "Delete cell" }));

  fireEvent.pointerMove(first, { pointerType: "mouse" });
  expect(first).toHaveAttribute("data-state", "closed");
  await act(async () => vi.advanceTimersByTimeAsync(400));
  expect(first).toHaveAttribute("data-state", "delayed-open");

  fireEvent.pointerLeave(first, { pointerType: "mouse" });
  fireEvent.pointerMove(third, { pointerType: "mouse" });
  expect(third).toHaveAttribute("data-state", "instant-open");

  // A host update can remove the hovered cell without a pointerleave event.
  act(() => host(documentFixture()));
  expect(third).not.toBeInTheDocument();
  await act(async () => vi.advanceTimersByTimeAsync(1000));
  fireEvent.pointerMove(first, { pointerType: "mouse" });
  expect(first).toHaveAttribute("data-state", "closed");
  await act(async () => vi.advanceTimersByTimeAsync(400));
  expect(first).toHaveAttribute("data-state", "delayed-open");
});

describe.each([2, 25])("cell render isolation with %i cells", (count) => {
  it("does not re-render other cells on a keystroke", async () => {
    const { store, model, renders } = await setup(count);
    await act(async () => {
      editorMountScheduler.promote("c1");
      await vi.runOnlyPendingTimersAsync();
    });
    const view =
      store.get(notebookAtom).cellHandles[cellId("c1")].current?.editorView;
    invariant(view, "The cell editor must be mounted");
    renders.reset();
    await act(async () => {
      view.dispatch({
        changes: { from: view.state.doc.length, insert: "2" },
      });
    });
    expect(store.get(model.documentAtom)?.cells.get(cellId("c1"))?.code).toBe(
      "x = 12",
    );
    expect(Object.keys(renders.counts())).toEqual(["c1"]);
    expect(store.get(model.syncStatusAtom).status).toBe("pending");
    renders.reset();
    await act(async () => {
      // Include the debounce window and delayed console work in the measurement.
      await vi.advanceTimersByTimeAsync(200);
    });
    expect(store.get(model.syncStatusAtom).status).toBe("sending");
    expect(Object.keys(renders.counts())).toEqual([]);
  });

  it("re-renders only the cell targeted by a kernel update", async () => {
    const { store, replica, renders } = await setup(count);
    for (const execution of [
      MockExecutions.queued("c2"),
      MockExecutions.running("c2"),
      MockExecutions.completed("c2"),
    ]) {
      renders.reset();
      await act(async () => {
        store.set(
          replica.executionsAtom,
          MockExecutions.inputs([execution]).executions,
        );
      });
      expect(Object.keys(renders.counts())).toEqual(["c2"]);
    }
  });
});
