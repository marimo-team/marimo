/* Copyright 2026 Marimo. All rights reserved. */

import { describe, expect, it } from "vitest";
import type { Snippet } from "@/core/network/types";
import { getSnippetCellsToInsert } from "../snippet-sections";

const snippet: Snippet = {
  title: "Report",
  sections: [
    { id: "title", html: "<h1>Report</h1>", code: 'mo.md("# Report")' },
    { id: "load", code: "df = load()" },
    { id: "heading", html: "<h2>Results</h2>", code: 'mo.md("## Results")' },
    { id: "plot", code: "plot(df)" },
  ],
};

describe("getSnippetCellsToInsert", () => {
  it("inserts only code cells by default", () => {
    expect(
      getSnippetCellsToInsert(snippet, { includeMarkdown: false }),
    ).toEqual(["df = load()", "plot(df)"]);
  });

  it("includes markdown cells in order, except the leading title cell", () => {
    expect(getSnippetCellsToInsert(snippet, { includeMarkdown: true })).toEqual(
      ["df = load()", 'mo.md("## Results")', "plot(df)"],
    );
  });

  it("keeps a leading code cell", () => {
    const withoutTitle: Snippet = {
      title: "No title",
      sections: snippet.sections.slice(1),
    };
    expect(
      getSnippetCellsToInsert(withoutTitle, { includeMarkdown: true }),
    ).toEqual(["df = load()", 'mo.md("## Results")', "plot(df)"]);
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
      getSnippetCellsToInsert(fromOlderServer, { includeMarkdown: true }),
    ).toEqual(["df = load()"]);
  });
});
