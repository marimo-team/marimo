/* Copyright 2026 Marimo. All rights reserved. */

import { fireEvent, render, screen } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import { afterEach, expect, it, vi } from "vitest";
import { setupNotebook } from "@/core/cells/__tests__/harness";
import { addSetupCellAtom } from "@/core/cells/actions";
import type { CellColumnId } from "@/core/cells/layout";
import { LanguageAdapters } from "@/core/codemirror/language/LanguageAdapters";
import * as executions from "@/core/executions";
import { AddCellButtons } from "../cell-array";

const stops: Array<() => void> = [];
afterEach(() => {
  stops.splice(0).forEach((stop) => stop());
  vi.restoreAllMocks();
});

it("offers only cell languages in the add-cell tray", () => {
  render(
    <Provider store={createStore()}>
      <AddCellButtons columnId={"column-1" as CellColumnId} />
    </Provider>,
  );
  expect(
    screen.getAllByRole("button").map((button) => button.textContent),
  ).toEqual(["Python", "Markdown", "SQL"]);
});

it.each([
  { name: "SQL", code: LanguageAdapters.sql.defaultCode, setup: false },
  {
    name: "Markdown",
    code: LanguageAdapters.markdown.defaultCode,
    setup: true,
  },
])(
  "adds $name at the bottom and runs only the new import at the top",
  ({ name, code, setup }) => {
    const run = vi.spyOn(executions, "runCells").mockResolvedValue();
    const { store, columnIds, order, cellIn, notebook } = setupNotebook(stops);
    if (setup) {
      store.set(addSetupCellAtom, { code: "import math" });
    }
    render(
      <Provider store={store}>
        <AddCellButtons columnId={columnIds()[0]} />
      </Provider>,
    );
    fireEvent.click(screen.getByRole("button", { name }));

    expect(order().map((id) => cellIn(id)?.code)).toEqual([
      ...(setup ? ["import math"] : []),
      "import marimo as mo",
      "x = 1",
      "y = 2",
      code,
    ]);
    expect(run).toHaveBeenCalledExactlyOnceWith(expect.anything(), [
      order()[setup ? 1 : 0],
    ]);
    expect(notebook().scrollKey).toBe(order().at(-1));
  },
);
