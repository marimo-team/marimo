/* Copyright 2026 Marimo. All rights reserved. */

import { runCells } from "../executions";
import { type JotaiStore, store } from "../state/jotai";
import { variablesAtom } from "../variables/state";
import type { VariableName } from "../variables/types";
import { notebookAtom } from "./cells";
import type { CreateCell, CreateCellOptions } from "./actions";
import { CellId, SETUP_CELL_ID } from "./ids";
import { layoutAtom } from "./layout";

/**
 * Checks if any Python imports are missing from the current file and adds them if necessary.
 * @param moduleName The name of the module to import.
 * @param variableName The name of the variable to import.
 */
export function maybeAddMissingImport({
  moduleName,
  variableName,
  onAddImport,
  appStore = store,
}: {
  moduleName: string;
  variableName: string;
  onAddImport: (importStatement: string) => void;
  appStore?: typeof store;
}): boolean {
  const variables = appStore.get(variablesAtom);
  if (variables[variableName as VariableName]?.declaredBy.length) {
    return false;
  }

  // Check if the import statement already exists in the notebook.
  const { cellData, cellIds } = appStore.get(notebookAtom);
  const regex = new RegExp(
    `import[ \t]+${moduleName}[ \t]+as[ \t]+${variableName}`,
    "g",
  );
  for (const cell of cellIds) {
    if (regex.test(cellData[cell].code)) {
      return false;
    }
  }

  const importStatement = `import ${moduleName} as ${variableName}`;
  onAddImport(importStatement);

  return true;
}

/**
 * Adds a missing marimo import at the top, below any setup cell.
 * @param autoInstantiate Whether to automatically run the cell.
 * @param createCell The command that creates a cell.
 *
 * Returns the ID of the new cell if added, otherwise null.
 */
export function maybeAddMarimoImport({
  appStore,
  autoInstantiate,
  createCell,
}: {
  appStore: JotaiStore;
  autoInstantiate: boolean;
  createCell: CreateCell;
}): CellId | null {
  const firstColumn = appStore.get(layoutAtom).columns[0];
  const before = firstColumn.ids.find((id) => id !== SETUP_CELL_ID);
  return addImport({
    appStore,
    moduleName: "marimo",
    variableName: "mo",
    autoInstantiate,
    createCell,
    placement: { before },
  });
}

export function maybeAddAltairImport({
  autoInstantiate,
  createCell,
  fromCellId,
}: {
  autoInstantiate: boolean;
  createCell: CreateCell;
  fromCellId?: CellId | null;
}): CellId | null {
  return addImport({
    moduleName: "altair",
    variableName: "alt",
    autoInstantiate,
    createCell,
    placement: { after: fromCellId },
  });
}

/** Create the import cell, and run it when the notebook runs on its own. */
function addImport({
  appStore = store,
  moduleName,
  variableName,
  autoInstantiate,
  createCell,
  placement,
}: {
  appStore?: JotaiStore;
  moduleName: string;
  variableName: string;
  autoInstantiate: boolean;
  createCell: CreateCell;
  placement: Pick<CreateCellOptions, "after" | "before">;
}): CellId | null {
  let newCellId: CellId | null = null;
  maybeAddMissingImport({
    appStore,
    moduleName,
    variableName,
    onAddImport: (importStatement) => {
      const id = CellId.create();
      const created = createCell({
        ...placement,
        id,
        code: importStatement,
        skipIfCodeExists: true,
        focus: false,
      });
      newCellId = created === null ? null : id;
      if (autoInstantiate && newCellId !== null) {
        void runCells(appStore, [newCellId]);
      }
    },
  });
  return newCellId;
}
