/* Copyright 2026 Marimo. All rights reserved. */

import type { CreateCell } from "@/core/cells/actions";
import { maybeAddMarimoImport } from "@/core/cells/add-missing-import";
import type { CellId } from "@/core/cells/ids";
import type { Snippet } from "@/core/network/types";

export interface SnippetCell {
  code: string;
  isMarkdown: boolean;
}

/**
 * The cells to insert for a snippet, in order. Markdown sections are only
 * included with `includeMarkdown`, and the first markdown section is always
 * skipped because it holds the snippet's title and description.
 */
export function getSnippetCellsToInsert(
  snippet: Snippet,
  { includeMarkdown }: { includeMarkdown: boolean },
): SnippetCell[] {
  const titleIndex = snippet.sections.findIndex((section) =>
    Boolean(section.html),
  );
  return snippet.sections.flatMap((section, index) => {
    if (!section.code) {
      return [];
    }
    const isMarkdown = Boolean(section.html);
    if (isMarkdown && (!includeMarkdown || index === titleIndex)) {
      return [];
    }
    return [{ code: section.code, isMarkdown }];
  });
}

/** Inserts the cells below `after`, keeping their order. */
export function insertSnippetCells({
  cells,
  after,
  createCell,
}: {
  cells: SnippetCell[];
  after: CellId | null;
  createCell: CreateCell;
}): void {
  for (const { code, isMarkdown } of cells.toReversed()) {
    createCell({
      after,
      code,
      // Repeated headings or separators are intentional in markdown
      skipIfCodeExists: !isMarkdown,
    });
  }
  if (cells.some((cell) => cell.isMarkdown)) {
    // Added last so the import lands above the snippet cells
    maybeAddMarimoImport({
      autoInstantiate: true,
      createCell,
      fromCellId: after,
    });
  }
}
