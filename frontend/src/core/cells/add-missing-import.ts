/* Copyright 2026 Marimo. All rights reserved. */

import { parser } from "@lezer/python";
import { PyKeyword } from "../codemirror/python-node-names";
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

  const { cellData, cellIds } = appStore.get(notebookAtom);
  const importPattern = new RegExp(
    `\\bimport[ \\t]+${moduleName}[ \\t]+as[ \\t]+${variableName}\\b`,
    "g",
  );
  for (const cell of cellIds) {
    const { code } = cellData[cell];
    const matches = [...code.matchAll(importPattern)];
    if (matches.length === 0) {
      continue;
    }
    const syntax = parser.parse(code);
    if (
      matches.some(
        ({ index }) => syntax.resolveInner(index, 1).name === PyKeyword.Import,
      )
    ) {
      return false;
    }
  }

  const importStatement = `import ${moduleName} as ${variableName}`;
  onAddImport(importStatement);

  return true;
}

/** Bind the action that inserts a missing marimo import below any setup cell. */
export function bindMarimoImport(store: JotaiStore, createCell: CreateCell) {
  return ({ autoInstantiate }: { autoInstantiate: boolean }): CellId | null => {
    const firstColumn = store.get(layoutAtom).columns[0];
    const before = firstColumn.ids.find((id) => id !== SETUP_CELL_ID);
    return addImport(store, {
      moduleName: "marimo",
      variableName: "mo",
      autoInstantiate,
      createCell,
      placement: { before },
    });
  };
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
  return addImport(store, {
    moduleName: "altair",
    variableName: "alt",
    autoInstantiate,
    createCell,
    placement: { after: fromCellId },
  });
}

/** Create the import cell, and run it when the notebook runs on its own. */
function addImport(
  store: JotaiStore,
  {
    moduleName,
    variableName,
    autoInstantiate,
    createCell,
    placement,
  }: {
    moduleName: string;
    variableName: string;
    autoInstantiate: boolean;
    createCell: CreateCell;
    placement: Pick<CreateCellOptions, "after" | "before">;
  },
): CellId | null {
  let newCellId: CellId | null = null;
  maybeAddMissingImport({
    appStore: store,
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
        void runCells(store, [newCellId]);
      }
    },
  });
  return newCellId;
}
