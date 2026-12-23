/* Copyright 2026 Marimo. All rights reserved. */
import type { EditorState } from "@codemirror/state";
import { getNotebook } from "@/core/cells/cells";
import type { CellId } from "@/core/cells/ids";
import { arrayShallowEquals } from "@/utils/arrays";
import { memoizeLastValue } from "@/utils/once";
import { getCellCode } from "../language/cell-code";
import { sortImportsFirst } from "./getCodes";

export class CopilotDocument {
  // The cell code map enumerates array-index IDs first, then other IDs in notebook order.
  private readonly cellCodeOrder = memoizeLastValue((ids: CellId[]) =>
    Object.values(Object.fromEntries(ids.map((id) => [id, id] as const))),
  );
  private readonly editorCode = new WeakMap<EditorState, string>();
  private prefixCells: string[] = [];
  private prefix = "";
  private activeCode: string | undefined;
  private text = "";

  private codeForEditor(state: EditorState): string {
    let code = this.editorCode.get(state);
    if (code === undefined) {
      code = getCellCode(state);
      this.editorCode.set(state, code);
    }
    return code;
  }

  public assemble(currentCode: string): string {
    const { cellIds, cellHandles, cells } = getNotebook();
    const prefixCells: string[] = [];
    for (const id of this.cellCodeOrder(cellIds)) {
      // Mounted editors can have newer text than the notebook store.
      const source = cells.get(id)?.code;
      if (source == null) {
        continue;
      }
      const state = cellHandles[id]?.current?.editorView?.state;
      const code = state ? this.codeForEditor(state) : source;
      if (code && code !== currentCode) {
        prefixCells.push(code);
      }
    }

    if (!arrayShallowEquals(this.prefixCells, prefixCells)) {
      this.prefixCells = prefixCells;
      this.prefix = prefixCells.length
        ? `${sortImportsFirst(prefixCells).join("\n")}\n`
        : "";
    } else if (this.activeCode === currentCode) {
      return this.text;
    }
    this.activeCode = currentCode;
    this.text = this.prefix + currentCode;
    return this.text;
  }
}
