/* Copyright 2026 Marimo. All rights reserved. */

import { readNotebook } from "@/core/cells/cells";
import { displayCellName } from "@/core/cells/names";
import type { JotaiStore } from "@/core/state/jotai";
import { AIContextProvider, type AIContextItem } from "../registry";
import { contextToXml } from "../utils";

interface CellContextItem extends AIContextItem {
  type: "cell";
  data: { cellId: string; code: string };
}

export class CellContextProvider extends AIContextProvider<CellContextItem> {
  public readonly title = "Cells";
  public readonly mentionPrefix = "@";
  public readonly contextType = "cell";

  private readonly store: JotaiStore;

  public constructor(store: JotaiStore) {
    super();
    this.store = store;
  }

  public getItems(): CellContextItem[] {
    const notebook = readNotebook(this.store.get);
    return notebook.cellIds.flatMap((cellId, index) => {
      const cell = notebook.cells.get(cellId);
      if (cell?.code == null) {
        return [];
      }
      return {
        uri: this.asURI(cellId),
        name: displayCellName(cell.name, index),
        type: this.contextType,
        description: "Cell code",
        data: { cellId, code: cell.code },
      };
    });
  }

  public formatCompletion(item: CellContextItem) {
    return {
      ...this.createBasicCompletion(item),
      label: `${this.mentionPrefix}${item.name}`,
    };
  }

  public formatContext(item: CellContextItem) {
    return contextToXml({
      type: "cell",
      data: { cellId: item.data.cellId, name: item.name },
      details: item.data.code || "This cell is empty.",
    });
  }
}
