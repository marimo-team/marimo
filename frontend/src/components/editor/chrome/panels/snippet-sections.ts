/* Copyright 2026 Marimo. All rights reserved. */

import type { Snippet } from "@/core/network/types";

/**
 * The cell sources to insert for a snippet, in order. Markdown sections are
 * only included with `includeMarkdown`, and a leading markdown section is
 * always skipped because it holds the snippet's title and description.
 */
export function getSnippetCellsToInsert(
  snippet: Snippet,
  { includeMarkdown }: { includeMarkdown: boolean },
): string[] {
  return snippet.sections.flatMap((section, index) => {
    if (!section.code) {
      return [];
    }
    const isMarkdown = Boolean(section.html);
    if (isMarkdown && (!includeMarkdown || index === 0)) {
      return [];
    }
    return [section.code];
  });
}
