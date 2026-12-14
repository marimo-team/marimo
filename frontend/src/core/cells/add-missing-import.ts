/* Copyright 2026 Marimo. All rights reserved. */

import { parser } from "@lezer/python";
import {
  PyKeyword,
  PyNode,
  SCOPE_CREATING_NODES,
} from "../codemirror/python-node-names";
import { runCells } from "../executions";
import { store } from "../state/jotai";
import { variablesAtom } from "../variables/state";
import type { VariableName } from "../variables/types";
import { notebookAtom } from "./cells";
import type { CreateCell, CreateCellOptions } from "./actions";
import { CellId } from "./ids";

function hasAliasedImport(
  code: string,
  moduleName: string,
  variableName: string,
): boolean {
  if (!code.includes(moduleName)) {
    return false;
  }

  const target = `${moduleName} as ${variableName}`;
  let found = false;
  parser.parse(code).iterate({
    enter: ({ name, node, to }) => {
      if (found || SCOPE_CREATING_NODES.has(name)) {
        return false;
      }
      const keyword = node.firstChild;
      if (
        name === PyNode.ImportStatement &&
        keyword?.name === PyKeyword.Import
      ) {
        found = code
          .slice(keyword.to, to)
          .replaceAll(/\\\r?\n/g, "")
          .split(",")
          .some((entry) => entry.trim().replaceAll(/\s+/g, " ") === target);
      }
    },
  });
  return found;
}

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
  for (const cell of cellIds) {
    if (hasAliasedImport(cellData[cell].code, moduleName, variableName)) {
      return false;
    }
  }

  const importStatement = `import ${moduleName} as ${variableName}`;
  onAddImport(importStatement);

  return true;
}

/**
 * Adds a marimo import to the notebook if not already present.
 * @param autoInstantiate Whether to automatically run the cell.
 * @param createCell The command that creates a cell.
 * @param fromCellId The cell to add the import next to.
 * @param before Whether to add the import before or after the cell.
 *
 * Returns the ID of the new cell if added, otherwise null.
 */
export function maybeAddMarimoImport({
  autoInstantiate,
  createCell,
  fromCellId,
  before,
}: {
  autoInstantiate: boolean;
  createCell: CreateCell;
  fromCellId?: CellId | null;
  before?: boolean;
}): CellId | null {
  return addImport({
    moduleName: "marimo",
    variableName: "mo",
    autoInstantiate,
    createCell,
    placement: before ? { before: fromCellId } : { after: fromCellId },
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
}): CellId | null {
  let newCellId: CellId | null = null;
  maybeAddMissingImport({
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
