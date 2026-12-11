/* Copyright 2026 Marimo. All rights reserved. */

import { beforeEach, describe, expect, it, vi } from "vitest";
import type { CreateCell } from "@/core/cells/actions";
import { maybeAddMarimoImport } from "@/core/cells/add-missing-import";
import type { CellId } from "@/core/cells/ids";
import type { Snippet } from "@/core/network/types";
import {
  getSnippetCellsToInsert,
  insertSnippetCells,
} from "../snippet-sections";

vi.mock("@/core/cells/add-missing-import", () => ({
  maybeAddMarimoImport: vi.fn(),
}));

const snippet: Snippet = {
  title: "Report",
  sections: [
    { id: "title", html: "<h1>Report</h1>", code: 'mo.md("# Report")' },
    { id: "load", code: "df = load()" },
    { id: "heading", html: "<h2>Results</h2>", code: 'mo.md("## Results")' },
    { id: "plot", code: "plot(df)" },
  ],
};

const codeOf = (cells: { code: string }[]) => cells.map((cell) => cell.code);

describe("getSnippetCellsToInsert", () => {
  it("inserts only code cells by default", () => {
    expect(
      getSnippetCellsToInsert(snippet, { includeMarkdown: false }),
    ).toEqual([
      { code: "df = load()", isMarkdown: false },
      { code: "plot(df)", isMarkdown: false },
    ]);
  });

  it("includes markdown cells in order, except the title cell", () => {
    expect(getSnippetCellsToInsert(snippet, { includeMarkdown: true })).toEqual(
      [
        { code: "df = load()", isMarkdown: false },
        { code: 'mo.md("## Results")', isMarkdown: true },
        { code: "plot(df)", isMarkdown: false },
      ],
    );
  });

  it("skips the title even when code comes before it", () => {
    const setupFirst: Snippet = {
      title: "Setup first",
      sections: [
        { id: "setup", code: "import pandas as pd" },
        { id: "title", html: "<h1>Title</h1>", code: 'mo.md("# Title")' },
        { id: "load", code: "df = load()" },
      ],
    };
    expect(
      codeOf(getSnippetCellsToInsert(setupFirst, { includeMarkdown: true })),
    ).toEqual(["import pandas as pd", "df = load()"]);
  });

  it("returns no markdown when the title is the only markdown cell", () => {
    const titleOnly: Snippet = {
      title: "Title only",
      sections: snippet.sections.slice(0, 2),
    };
    expect(
      getSnippetCellsToInsert(titleOnly, { includeMarkdown: true }),
    ).toEqual(getSnippetCellsToInsert(titleOnly, { includeMarkdown: false }));
  });

  it("skips markdown sections without source", () => {
    const fromOlderServer: Snippet = {
      title: "Old",
      sections: [
        { id: "title", html: "<h1>Old</h1>" },
        { id: "load", code: "df = load()" },
        { id: "note", html: "<p>note</p>" },
      ],
    };
    expect(
      codeOf(
        getSnippetCellsToInsert(fromOlderServer, { includeMarkdown: true }),
      ),
    ).toEqual(["df = load()"]);
  });
});

describe("insertSnippetCells", () => {
  const after = "cell-1" as CellId;
  let createCell: ReturnType<typeof vi.fn<CreateCell>>;

  beforeEach(() => {
    vi.mocked(maybeAddMarimoImport).mockClear();
    createCell = vi.fn<CreateCell>(() => null);
  });

  it("inserts cells in reverse so they keep their order below the anchor", () => {
    insertSnippetCells({
      cells: [
        { code: "a = 1", isMarkdown: false },
        { code: "b = 2", isMarkdown: false },
      ],
      after,
      createCell,
    });
    expect(createCell.mock.calls.map(([options]) => options?.code)).toEqual([
      "b = 2",
      "a = 1",
    ]);
  });

  it("skips existing code cells but keeps repeated markdown", () => {
    insertSnippetCells({
      cells: [
        { code: "df = load()", isMarkdown: false },
        { code: 'mo.md("---")', isMarkdown: true },
      ],
      after,
      createCell,
    });
    expect(createCell).toHaveBeenCalledWith({
      after,
      code: 'mo.md("---")',
      skipIfCodeExists: false,
    });
    expect(createCell).toHaveBeenCalledWith({
      after,
      code: "df = load()",
      skipIfCodeExists: true,
    });
  });

  it("adds the marimo import after inserting markdown", () => {
    insertSnippetCells({
      cells: [{ code: 'mo.md("## Results")', isMarkdown: true }],
      after,
      createCell,
    });
    expect(maybeAddMarimoImport).toHaveBeenCalledExactlyOnceWith({
      autoInstantiate: true,
      createCell,
      fromCellId: after,
    });
    expect(
      vi.mocked(maybeAddMarimoImport).mock.invocationCallOrder[0],
    ).toBeGreaterThan(createCell.mock.invocationCallOrder[0]);
  });

  it("does not add the marimo import for code-only inserts", () => {
    insertSnippetCells({
      cells: [{ code: "df = load()", isMarkdown: false }],
      after,
      createCell,
    });
    expect(maybeAddMarimoImport).not.toHaveBeenCalled();
  });
});
