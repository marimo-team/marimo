/* Copyright 2026 Marimo. All rights reserved. */
import { EditorView } from "@codemirror/view";
import { seedEditor } from "@/__mocks__/editor";
import { MockNotebook } from "@/__mocks__/notebook";
import { describe, expect, it } from "vitest";
import { setNotebookAnalysis } from "@/__tests__/notebook-analysis";
import { cellId, variableName } from "@/__tests__/branded";

import { store } from "@/core/state/jotai";
import {
  getCodes,
  getTopologicalCellIds,
  topologicalCodesAtom,
} from "../getCodes";

const Cells = {
  cell1: cellId("cell1"),
  cell2: cellId("cell2"),
  cell3: cellId("cell3"),
  cell4: cellId("cell4"),
};

const Variables = {
  var1: variableName("var1"),
  var2: variableName("var2"),
  var3: variableName("var3"),
};

describe("getTopologicalCellIds", () => {
  it("should return topologically sorted cell IDs", () => {
    // Setup mock data
    const cellIds = [Cells.cell1, Cells.cell2, Cells.cell3, Cells.cell4];
    const variables = {
      [Variables.var1]: {
        name: Variables.var1,
        declaredBy: [Cells.cell1],
        usedBy: [Cells.cell2, Cells.cell3],
      },
      [Variables.var2]: {
        name: Variables.var2,
        declaredBy: [Cells.cell2],
        usedBy: [Cells.cell4],
      },
      [Variables.var3]: {
        name: Variables.var3,
        declaredBy: [Cells.cell3],
        usedBy: [],
      },
    };

    const result = getTopologicalCellIds(cellIds, variables);

    // Assert the result
    expect(result).toEqual(["cell1", "cell2", "cell3", "cell4"]);
  });

  it("should return sorted basic cell ids", () => {
    const cellIds = [Cells.cell1, Cells.cell2];
    // Cell 1:
    // mo.

    // Cell 2:
    // import marimo as mo

    let result = getTopologicalCellIds(cellIds, {
      [Variables.var1]: {
        name: Variables.var1,
        declaredBy: [Cells.cell2],
        usedBy: [Cells.cell1],
      },
    });
    expect(result).toEqual(["cell2", "cell1"]);

    // Swap them around
    result = getTopologicalCellIds([Cells.cell2, Cells.cell1], {
      [Variables.var1]: {
        name: Variables.var1,
        declaredBy: [Cells.cell2],
        usedBy: [Cells.cell1],
      },
    });
    expect(result).toEqual(["cell2", "cell1"]);
  });

  it("should put new cells (with no dependencies) at the end", () => {
    const cellIds = [Cells.cell1, Cells.cell2, Cells.cell3, Cells.cell4];
    const variables = {
      [Variables.var1]: {
        name: Variables.var1,
        declaredBy: [Cells.cell2],
        usedBy: [Cells.cell3],
      },
    };
    const result = getTopologicalCellIds(cellIds, variables);
    expect(result).toEqual(["cell2", "cell1", "cell3", "cell4"]);
  });
});

describe("getCodes", () => {
  it("returns the active cell when the notebook has no other code", () => {
    seedEditor(store, MockNotebook.notebookState());
    expect(getCodes("print(42)")).toBe("print(42)");
  });

  it("combines live edits and unmounted source, placing imports first", () => {
    const notebook = MockNotebook.notebookState({
      cells: {
        [Cells.cell1]: { code: "x = 1" },
        [Cells.cell2]: { code: "import os" },
      },
    });
    const view = new EditorView({ doc: "x = 2" });
    try {
      notebook.cellHandles[Cells.cell1].current = { editorView: view };
      seedEditor(store, notebook);
      expect(getCodes("print(x)")).toBe("import os\nx = 2\nprint(x)");
    } finally {
      view.destroy();
    }
  });
});

describe("topologicalCodesAtom", () => {
  it("orders visible source by dependency and keeps empty cells", () => {
    seedEditor(
      store,
      MockNotebook.notebookState({
        cells: {
          [Cells.cell1]: { code: "print(x)" },
          [Cells.cell2]: { code: "x = 1" },
          [Cells.cell3]: { code: null },
          [Cells.cell4]: { code: "" },
        },
      }),
    );
    setNotebookAnalysis(store, {
      [Cells.cell2]: { defs: [Variables.var1] },
      [Cells.cell1]: { refs: [Variables.var1] },
    });
    expect(store.get(topologicalCodesAtom)).toEqual({
      cellIds: [Cells.cell2, Cells.cell1, Cells.cell4],
      codes: {
        [Cells.cell1]: "print(x)",
        [Cells.cell2]: "x = 1",
        [Cells.cell4]: "",
      },
    });
  });
});
