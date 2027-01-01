/* Copyright 2026 Marimo. All rights reserved. */

import { beforeEach, describe, expect, it, vi } from "vitest";
import { MockNotebook } from "@/__mocks__/notebook";
import type { CreateCell, CreateCellOptions } from "@/core/cells/actions";
import { maybeAddMarimoImport } from "@/core/cells/add-missing-import";
import { notebookAtom } from "@/core/cells/cells";
import type { CellId } from "@/core/cells/ids";
import type { Snippet } from "@/core/network/types";
import { store } from "@/core/state/jotai";
import {
  getSnippetCellsToInsert,
  getSnippetInsertActions,
  insertSnippetCells,
  type SnippetCell,
} from "../snippet-sections";

vi.mock("@/core/cells/add-missing-import", () => ({
  maybeAddMarimoImport: vi.fn(() => null),
}));

const snippet: Snippet = {
  title: "Report",
  titleSectionId: "title",
  sections: [
    { id: "title", html: "<h1>Report</h1>", code: 'mo.md("# Report")' },
    { id: "load", code: "df = load()" },
    { id: "heading", html: "<h2>Results</h2>", code: 'mo.md("## Results")' },
    { id: "plot", code: "plot(df)" },
  ],
};

const markdownOnly: Snippet = {
  title: "Notes",
  titleSectionId: "title",
  sections: [
    { id: "title", html: "<h1>Notes</h1>", code: 'mo.md("# Notes")' },
    { id: "body", html: "<p>Body</p>", code: 'mo.md("Body")' },
  ],
};

const codeOf = (cells: SnippetCell[]) => cells.map((cell) => cell.code);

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

  it("skips the section the title came from, not the first markdown", () => {
    const introFirst: Snippet = {
      title: "Report",
      titleSectionId: "title",
      sections: [
        { id: "intro", html: "<p>Intro</p>", code: 'mo.md("Intro")' },
        { id: "title", html: "<h1>Report</h1>", code: 'mo.md("# Report")' },
        { id: "load", code: "df = load()" },
      ],
    };
    expect(
      codeOf(getSnippetCellsToInsert(introFirst, { includeMarkdown: true })),
    ).toEqual(['mo.md("Intro")', "df = load()"]);
  });

  it("keeps every markdown section when the snippet has no title", () => {
    const untitled: Snippet = {
      title: "",
      titleSectionId: null,
      sections: [
        { id: "note", html: "<p>Note</p>", code: 'mo.md("Note")' },
        { id: "load", code: "df = load()" },
      ],
    };
    expect(
      codeOf(getSnippetCellsToInsert(untitled, { includeMarkdown: true })),
    ).toEqual(['mo.md("Note")', "df = load()"]);
  });

  it("skips sections without source", () => {
    const withoutSource: Snippet = {
      title: "Old",
      sections: [
        { id: "note", html: "<p>note</p>" },
        { id: "load", code: "df = load()" },
      ],
    };
    expect(
      codeOf(getSnippetCellsToInsert(withoutSource, { includeMarkdown: true })),
    ).toEqual(["df = load()"]);
  });
});

describe("getSnippetInsertActions", () => {
  it("offers Insert snippet as a secondary action when there is markdown", () => {
    const { primary, secondary } = getSnippetInsertActions(snippet);
    expect(primary.label).toBe("Insert code");
    expect(codeOf(primary.cells)).toEqual(["df = load()", "plot(df)"]);
    expect(secondary?.label).toBe("Insert snippet");
    expect(secondary?.cells).toHaveLength(3);
  });

  it("has no secondary action when the only markdown is the title", () => {
    const titleAndCode: Snippet = {
      ...snippet,
      sections: snippet.sections.slice(0, 2),
    };
    const { primary, secondary } = getSnippetInsertActions(titleAndCode);
    expect(primary.label).toBe("Insert code");
    expect(secondary).toBeNull();
  });

  it("makes Insert snippet the primary action for markdown-only snippets", () => {
    const { primary, secondary } = getSnippetInsertActions(markdownOnly);
    expect(primary).toEqual({
      label: "Insert snippet",
      cells: [{ code: 'mo.md("Body")', isMarkdown: true }],
    });
    expect(secondary).toBeNull();
  });

  it("returns an empty primary action when there is nothing to insert", () => {
    const titleOnly: Snippet = {
      ...markdownOnly,
      sections: markdownOnly.sections.slice(0, 1),
    };
    const { primary, secondary } = getSnippetInsertActions(titleOnly);
    expect(primary.cells).toEqual([]);
    expect(secondary).toBeNull();
  });
});

describe("insertSnippetCells", () => {
  const focused = "focused" as CellId;
  let created: CreateCellOptions[];
  let createCell: ReturnType<typeof vi.fn<CreateCell>>;

  // Mimics createCell: returns the new id, or null when skipping a duplicate.
  const makeCreateCell = (existingCode: string[] = []) =>
    vi.fn<CreateCell>((options = {}) => {
      if (
        options.skipIfCodeExists &&
        existingCode.includes(options.code ?? "")
      ) {
        return null;
      }
      created.push(options);
      return `new-${created.length}` as CellId;
    });

  const placements = () => created.map(({ after, code }) => [after, code]);

  beforeEach(() => {
    created = [];
    createCell = makeCreateCell();
    vi.mocked(maybeAddMarimoImport).mockReset().mockReturnValue(null);
  });

  it("inserts in source order, chaining each cell after the previous one", () => {
    insertSnippetCells({
      cells: [
        { code: "a = 1", isMarkdown: false },
        { code: "b = 2", isMarkdown: false },
        { code: "c = 3", isMarkdown: false },
      ],
      after: focused,
      createCell,
    });
    expect(placements()).toEqual([
      [focused, "a = 1"],
      ["new-1", "b = 2"],
      ["new-2", "c = 3"],
    ]);
  });

  it("keeps source order when no cell is focused", () => {
    insertSnippetCells({
      cells: [
        { code: "a = 1", isMarkdown: false },
        { code: "b = 2", isMarkdown: false },
      ],
      after: null,
      createCell,
    });
    expect(placements()).toEqual([
      [null, "a = 1"],
      ["new-1", "b = 2"],
    ]);
  });

  it("keeps the anchor when a duplicate code cell is skipped", () => {
    createCell = makeCreateCell(["a = 1"]);
    insertSnippetCells({
      cells: [
        { code: "a = 1", isMarkdown: false },
        { code: "b = 2", isMarkdown: false },
      ],
      after: focused,
      createCell,
    });
    expect(placements()).toEqual([[focused, "b = 2"]]);
  });

  it("dedupes code cells but keeps repeated markdown", () => {
    insertSnippetCells({
      cells: [
        { code: "df = load()", isMarkdown: false },
        { code: 'mo.md("---")', isMarkdown: true },
      ],
      after: focused,
      createCell,
    });
    expect(
      created.map(({ code, skipIfCodeExists }) => [code, skipIfCodeExists]),
    ).toEqual([
      ["df = load()", true],
      ['mo.md("---")', false],
    ]);
  });

  it.each([focused, null])(
    "places the generated import before the first inserted cell (anchor: %s)",
    (after) => {
      insertSnippetCells({
        cells: [
          { code: 'mo.md("## Results")', isMarkdown: true },
          { code: "plot(df)", isMarkdown: false },
        ],
        after,
        createCell,
      });
      expect(maybeAddMarimoImport).toHaveBeenCalledExactlyOnceWith({
        autoInstantiate: true,
        createCell,
        fromCellId: "new-1",
        before: true,
      });
      expect(placements()).toEqual([
        [after, 'mo.md("## Results")'],
        ["new-1", "plot(df)"],
      ]);
    },
  );

  it.each(["import marimo as mo\nimport math", "import math, marimo as mo"])(
    "does not duplicate the marimo import from a snippet cell: %s",
    async (imports) => {
      const actual = await vi.importActual<
        typeof import("@/core/cells/add-missing-import")
      >("@/core/cells/add-missing-import");
      vi.mocked(maybeAddMarimoImport).mockImplementation(
        actual.maybeAddMarimoImport,
      );
      const originalNotebook = store.get(notebookAtom);
      store.set(notebookAtom, MockNotebook.notebookState({ cellData: {} }));
      const createCell: CreateCell = ({ code = "" } = {}) => {
        const { cellData, cellIds } = store.get(notebookAtom);
        const id = `snippet-${cellIds.length}` as CellId;
        store.set(
          notebookAtom,
          MockNotebook.notebookState({
            cellData: { ...cellData, [id]: { code } },
          }),
        );
        return id;
      };
      try {
        const markdown = 'mo.md("## Results")';
        insertSnippetCells({
          cells: [
            { code: imports, isMarkdown: false },
            { code: markdown, isMarkdown: true },
          ],
          after: null,
          createCell,
        });
        const { cellIds, cellData } = store.get(notebookAtom);
        expect(cellIds.map((id) => cellData[id].code)).toEqual([
          imports,
          markdown,
        ]);
      } finally {
        store.set(notebookAtom, originalNotebook);
      }
    },
  );

  it("inserts after the original anchor when mo is already imported", () => {
    insertSnippetCells({
      cells: [{ code: 'mo.md("## Results")', isMarkdown: true }],
      after: focused,
      createCell,
    });
    expect(placements()).toEqual([[focused, 'mo.md("## Results")']]);
  });

  it("does not add the marimo import for code-only inserts", () => {
    insertSnippetCells({
      cells: [{ code: "df = load()", isMarkdown: false }],
      after: focused,
      createCell,
    });
    expect(maybeAddMarimoImport).not.toHaveBeenCalled();
  });
});
