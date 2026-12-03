/* Copyright 2026 Marimo. All rights reserved. */

import { act, fireEvent, render, screen } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cellFocusAtom } from "@/core/cells/focus";
import type { CellId } from "@/core/cells/ids";
import type { ConnectionState } from "@/core/session/types";
import { TooltipProvider } from "@/components/ui/tooltip";
import { CellDeleteShoulder, useCellHoverProps } from "../CellDeleteShoulder";

const deleteCell = vi.fn();
vi.mock("../useDeleteCell", () => ({
  useDeleteCellCallback: () => deleteCell,
}));

const FINE_QUERY = "(hover: hover) and (pointer: fine)";

let finePointer = true;
const listeners = new Set<() => void>();

function setFinePointer(value: boolean) {
  finePointer = value;
  act(() => {
    for (const listener of listeners) {
      listener();
    }
  });
}

const CELL_A = "a" as CellId;
const CELL_B = "b" as CellId;

function Cell(props: {
  cellId: CellId;
  status?: "idle" | "running";
  connectionState?: ConnectionState;
  showButton?: boolean;
  onKeyDown?: () => void;
}) {
  const hoverProps = useCellHoverProps(props.cellId);
  return (
    <TooltipProvider>
      <div
        data-testid={`cell-${props.cellId}`}
        onKeyDown={props.onKeyDown}
        {...hoverProps}
      >
        <CellDeleteShoulder
          cellId={props.cellId}
          status={props.status ?? "idle"}
          connectionState={props.connectionState ?? "OPEN"}
          showButton={props.showButton ?? true}
        />
      </div>
    </TooltipProvider>
  );
}

function renderCells(cells = [CELL_A, CELL_B], store = createStore()) {
  render(
    <Provider store={store}>
      {cells.map((id) => (
        <Cell key={id} cellId={id} />
      ))}
    </Provider>,
  );
  return store;
}

describe("CellDeleteShoulder", () => {
  beforeEach(() => {
    finePointer = true;
    listeners.clear();
    deleteCell.mockClear();
    vi.stubGlobal("matchMedia", (query: string) => ({
      get matches() {
        return query === FINE_QUERY && finePointer;
      },
      addEventListener: (_: string, cb: () => void) => listeners.add(cb),
      removeEventListener: (_: string, cb: () => void) => listeners.delete(cb),
    }));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("mounts no delete button while idle with a fine pointer", () => {
    renderCells();
    expect(screen.queryAllByTestId("delete-button")).toHaveLength(0);
  });

  it("mounts the button only in the hovered cell", () => {
    renderCells();
    fireEvent.pointerEnter(screen.getByTestId("cell-a"));
    expect(screen.getAllByTestId("delete-button")).toHaveLength(1);
    expect(
      screen.getByTestId("cell-a").querySelector("[data-testid=delete-button]"),
    ).not.toBeNull();

    fireEvent.pointerLeave(screen.getByTestId("cell-a"));
    expect(screen.queryAllByTestId("delete-button")).toHaveLength(0);
  });

  it("keeps the button mounted while the cell holds focus", () => {
    const store = renderCells();
    act(() => {
      store.set(cellFocusAtom, {
        focusedCellId: CELL_B,
        lastFocusedCellId: CELL_B,
      });
    });
    expect(
      screen.getByTestId("cell-b").querySelector("[data-testid=delete-button]"),
    ).not.toBeNull();
    expect(screen.getAllByTestId("delete-button")).toHaveLength(1);
  });

  it("does not mount the button when it is not allowed", () => {
    render(<Cell cellId={CELL_A} showButton={false} />);
    fireEvent.pointerEnter(screen.getByTestId("cell-a"));
    expect(screen.queryByTestId("delete-button")).toBeNull();
  });

  it("always mounts the button for coarse pointers", () => {
    finePointer = false;
    renderCells();
    expect(screen.getAllByTestId("delete-button")).toHaveLength(2);
  });

  it("follows pointer capability changes", () => {
    renderCells();
    expect(screen.queryAllByTestId("delete-button")).toHaveLength(0);
    setFinePointer(false);
    expect(screen.getAllByTestId("delete-button")).toHaveLength(2);
    setFinePointer(true);
    expect(screen.queryAllByTestId("delete-button")).toHaveLength(0);
  });

  it("uses one media query listener for many cells", () => {
    renderCells([CELL_A, CELL_B, "c" as CellId, "d" as CellId]);
    expect(listeners.size).toBe(1);
  });

  it("deletes the cell on click", () => {
    renderCells();
    fireEvent.pointerEnter(screen.getByTestId("cell-a"));
    fireEvent.click(screen.getByTestId("delete-button"));
    expect(deleteCell).toHaveBeenCalledWith({ cellId: CELL_A });
  });

  it("does not delete a running cell", () => {
    render(<Cell cellId={CELL_A} status="running" />);
    fireEvent.pointerEnter(screen.getByTestId("cell-a"));
    fireEvent.click(screen.getByTestId("delete-button"));
    expect(deleteCell).not.toHaveBeenCalled();
  });

  it("does not delete while the connection is closed", () => {
    render(<Cell cellId={CELL_A} connectionState="CLOSED" />);
    fireEvent.pointerEnter(screen.getByTestId("cell-a"));
    fireEvent.click(screen.getByTestId("delete-button"));
    expect(deleteCell).not.toHaveBeenCalled();
  });

  it("keeps Enter and Space from reaching cell navigation", () => {
    const onKeyDown = vi.fn();
    render(<Cell cellId={CELL_A} onKeyDown={onKeyDown} />);
    fireEvent.pointerEnter(screen.getByTestId("cell-a"));
    const button = screen.getByTestId("delete-button");

    fireEvent.keyDown(button, { key: "Enter" });
    fireEvent.keyDown(button, { key: " " });
    expect(onKeyDown).not.toHaveBeenCalled();

    fireEvent.keyDown(button, { key: "Enter", metaKey: true });
    fireEvent.keyDown(button, { key: "ArrowDown" });
    expect(onKeyDown).toHaveBeenCalledTimes(2);
  });
});
