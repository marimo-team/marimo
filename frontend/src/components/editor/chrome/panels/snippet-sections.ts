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
 * included with `includeMarkdown`, and the section the title was read from
 * is always skipped.
 */
export function getSnippetCellsToInsert(
  snippet: Snippet,
  { includeMarkdown }: { includeMarkdown: boolean },
): SnippetCell[] {
  return snippet.sections.flatMap((section) => {
    if (!section.code) {
      return [];
    }
    const isMarkdown = Boolean(section.html);
    const isTitle = section.id === snippet.titleSectionId;
    if (isMarkdown && (!includeMarkdown || isTitle)) {
      return [];
    }
    return [{ code: section.code, isMarkdown }];
  });
}

export interface SnippetInsertAction {
  label: "Insert code" | "Insert snippet";
  cells: SnippetCell[];
}

/**
 * The primary insert action and, when the snippet has both code and extra
 * markdown, a secondary one that also inserts the markdown.
 */
export function getSnippetInsertActions(snippet: Snippet): {
  primary: SnippetInsertAction;
  secondary: SnippetInsertAction | null;
} {
  const codeCells = getSnippetCellsToInsert(snippet, {
    includeMarkdown: false,
  });
  const allCells = getSnippetCellsToInsert(snippet, { includeMarkdown: true });
  const insertSnippet: SnippetInsertAction = {
    label: "Insert snippet",
    cells: allCells,
  };
  if (codeCells.length === 0) {
    return { primary: insertSnippet, secondary: null };
  }
  return {
    primary: { label: "Insert code", cells: codeCells },
    secondary: allCells.length > codeCells.length ? insertSnippet : null,
  };
}

/**
 * Inserts the cells below `after` in order, or at the end of the notebook
 * without an anchor.
 */
export function insertSnippetCells({
  cells,
  after,
  createCell,
}: {
  cells: SnippetCell[];
  after: CellId | null;
  createCell: CreateCell;
}): void {
  let anchor = after;
  let firstInsertedId: CellId | null = null;
  for (const { code, isMarkdown } of cells) {
    const createdId = createCell({
      after: anchor,
      code,
      // Repeated headings or separators are intentional in markdown
      skipIfCodeExists: !isMarkdown,
    });
    firstInsertedId ??= createdId;
    anchor = createdId ?? anchor;
  }
  if (firstInsertedId !== null && cells.some((cell) => cell.isMarkdown)) {
    // The inserted cells may already provide the import.
    maybeAddMarimoImport({
      autoInstantiate: true,
      createCell,
      fromCellId: firstInsertedId,
      before: true,
    });
  }
}
