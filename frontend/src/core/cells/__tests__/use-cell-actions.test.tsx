/* Copyright 2026 Marimo. All rights reserved. */
import { fireEvent, render, renderHook } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import type { PropsWithChildren } from "react";
import { afterEach, expect, it } from "vitest";
import { cellId } from "@/__tests__/branded";
import { useCellActions } from "../actions";
import { useReducerActions } from "../cells";
import { setupNotebook } from "./harness";

const stops: Array<() => void> = [];
afterEach(() => stops.splice(0).forEach((stop) => stop()));

it("shares cell actions across consumers of the same store", () => {
  const store = createStore();
  const wrapper = ({ children }: PropsWithChildren) => (
    <Provider store={store}>{children}</Provider>
  );
  const first = renderHook(useCellActions, { wrapper });
  const second = renderHook(useCellActions, { wrapper });
  const session = renderHook(useReducerActions, { wrapper });
  expect(second.result.current).toBe(first.result.current);
  expect(first.result.current.clearLogs).toBe(session.result.current.clearLogs);
});

it("writes to the current notebook when the Provider switches stores", () => {
  const first = setupNotebook(stops);
  const second = setupNotebook(stops);
  const id = cellId("new-cell");
  function CreateCellButton() {
    const { createCell } = useCellActions();
    return (
      <button type="button" onClick={() => createCell({ id, focus: false })}>
        Add cell
      </button>
    );
  }
  const buttonIn = (store: typeof first.store) => (
    <Provider store={store}>
      <CreateCellButton />
    </Provider>
  );
  const view = render(buttonIn(first.store));
  view.rerender(buttonIn(second.store));
  fireEvent.click(view.getByRole("button", { name: "Add cell" }));
  expect(second.order()).toContain(id);
  expect(first.order()).not.toContain(id);
});
