/* Copyright 2026 Marimo. All rights reserved. */

import type * as Protocol from "@marimo-team/client/protocol";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { cellId } from "@/__tests__/branded";
import { cell } from "@/core/notebook/document/__tests__/fixtures";
import { filenameAtom } from "@/core/saving/file-state";
import {
  collapseAllCellsAtom,
  collapseCellAtom,
  createCellAtom,
  deleteCellsAtom,
  expandAllCellsAtom,
  expandCellAtom,
  showCellIfHiddenAtom,
} from "../actions";
import { followCollapsedHeadings, getHeadingKeys } from "../collapsed-headings";
import type { CellId } from "../ids";
import { collapsedAtom, layoutAtom } from "../layout";
import type { Outline } from "../outline";
import { setupNotebook } from "./harness";

vi.mock("../scrollCellIntoView", () => ({
  focusAndScrollCellIntoView: vi.fn(),
}));

const stops: Array<() => void> = [];

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  for (const stop of stops.splice(0)) {
    stop();
  }
  window.localStorage.clear();
  vi.clearAllMocks();
});

function emitHtml(
  store: ReturnType<typeof setupNotebook>["store"],
  results: Map<CellId, readonly [Protocol.ExecutionOutput, Protocol.Output]>,
  id: CellId,
  html: string,
) {
  results.set(
    id,
    MockExecutions.shown(id, { mimetype: "text/html", data: html }),
  );
  MockExecutions.seed(store, [...results.values()]);
}

function mountFollow(store: ReturnType<typeof setupNotebook>["store"]) {
  const controller = new AbortController();
  stops.push(() => controller.abort());
  followCollapsedHeadings({ store, signal: controller.signal });
}

describe("getHeadingKeys", () => {
  it("builds unique keys from level, title, and occurrence index", () => {
    const [c1, c2, c3, c4, c5] = ["c1", "c2", "c3", "c4", "c5"].map(cellId);
    const outlines: Partial<Record<CellId, Outline>> = {
      [c1]: { items: [{ name: "Setup", level: 2 }] },
      [c2]: { items: [{ name: "Details", level: 4 }] },
      [c3]: { items: [{ name: "Setup", level: 2 }] },
      [c4]: {
        items: [
          { name: "Sub", level: 3 },
          { name: "Main", level: 1 },
        ],
      },
    };

    const keys = getHeadingKeys([c1, c2, c3, c4, c5], outlines);
    expect([...keys]).toEqual([
      [c1, "2:Setup#0"],
      [c3, "2:Setup#1"],
      [c4, "1:Main#0"],
    ]);
  });
});

describe("collapsed heading persistence", () => {
  it("persists collapsed headings per notebook and restores them across reloads with new cell ids", () => {
    const [c1, , c3] = ["c1", "c2", "c3"].map(cellId);
    const first = setupNotebook(stops, {
      c1: cell("c1", "mo.md('# Intro')"),
      c2: cell("c2", "x = 1"),
      c3: cell("c3", "mo.md('# Details')"),
      c4: cell("c4", "y = 2"),
    });
    first.store.set(filenameAtom, "notebook.py");
    mountFollow(first.store);

    const firstResults = new Map<
      CellId,
      readonly [Protocol.ExecutionOutput, Protocol.Output]
    >();
    emitHtml(first.store, firstResults, c1, "<h1>Intro</h1>");
    emitHtml(first.store, firstResults, c3, "<h1>Details</h1>");

    first.store.set(collapseCellAtom, { cellId: c1 });
    first.store.set(collapseCellAtom, { cellId: c3 });
    first.store.set(expandCellAtom, { cellId: c1 });

    // Simulate reload in a fresh store with completely different cell IDs
    const [n1, n2, n3, n4] = ["n1", "n2", "n3", "n4"].map(cellId);
    const second = setupNotebook(stops, {
      c1: null,
      c2: null,
      n1: cell("n1", "mo.md('# Intro')"),
      n2: cell("n2", "x = 1"),
      n3: cell("n3", "mo.md('# Details')"),
      n4: cell("n4", "y = 2"),
    });
    second.store.set(filenameAtom, "notebook.py");
    mountFollow(second.store);

    // Outlines arrive incrementally as cells execute
    const secondResults = new Map<
      CellId,
      readonly [Protocol.ExecutionOutput, Protocol.Output]
    >();
    emitHtml(second.store, secondResults, n1, "<h1>Intro</h1>");
    expect(second.visible()).toEqual([n1, n2, n3, n4]);

    emitHtml(second.store, secondResults, n3, "<h1>Details</h1>");
    expect(second.store.get(collapsedAtom)).toEqual(new Set([n3]));
    expect(second.visible()).toEqual([n1, n2, n3]);

    // A different notebook does not inherit the collapsed headings
    const other = setupNotebook(stops, {
      c1: null,
      c2: null,
      n1: cell("n1", "mo.md('# Details')"),
      n2: cell("n2", "y = 2"),
    });
    other.store.set(filenameAtom, "other.py");
    mountFollow(other.store);
    const otherResults = new Map<
      CellId,
      readonly [Protocol.ExecutionOutput, Protocol.Output]
    >();
    emitHtml(other.store, otherResults, n1, "<h1>Details</h1>");
    expect(other.store.get(collapsedAtom).size).toBe(0);
    expect(other.visible()).toEqual([n1, n2]);
  });

  it("disambiguates duplicate heading titles by position", () => {
    const [c1, , c3] = ["c1", "c2", "c3"].map(cellId);
    const first = setupNotebook(stops, {
      c1: cell("c1", "mo.md('## Setup')"),
      c2: cell("c2", "a = 1"),
      c3: cell("c3", "mo.md('## Setup')"),
      c4: cell("c4", "b = 2"),
    });
    first.store.set(filenameAtom, "dups.py");
    mountFollow(first.store);

    const firstResults = new Map<
      CellId,
      readonly [Protocol.ExecutionOutput, Protocol.Output]
    >();
    emitHtml(first.store, firstResults, c1, "<h2>Setup</h2>");
    emitHtml(first.store, firstResults, c3, "<h2>Setup</h2>");
    first.store.set(collapseCellAtom, { cellId: c3 });

    const [r1, r2, r3] = ["r1", "r2", "r3"].map(cellId);
    const second = setupNotebook(stops, {
      c1: null,
      c2: null,
      r1: cell("r1", "mo.md('## Setup')"),
      r2: cell("r2", "a = 1"),
      r3: cell("r3", "mo.md('## Setup')"),
      r4: cell("r4", "b = 2"),
    });
    second.store.set(filenameAtom, "dups.py");
    mountFollow(second.store);

    const secondResults = new Map<
      CellId,
      readonly [Protocol.ExecutionOutput, Protocol.Output]
    >();
    emitHtml(second.store, secondResults, r1, "<h2>Setup</h2>");
    emitHtml(second.store, secondResults, r3, "<h2>Setup</h2>");

    expect(second.store.get(collapsedAtom)).toEqual(new Set([r3]));
    expect(second.visible()).toEqual([r1, r2, r3]);
  });

  it("does not re-collapse an expanded heading when later outlines arrive", () => {
    const [c1, , c3] = ["c1", "c2", "c3"].map(cellId);
    const first = setupNotebook(stops, {
      c1: cell("c1", "mo.md('# First')"),
      c2: cell("c2", "a = 1"),
      c3: cell("c3", "mo.md('# Second')"),
      c4: cell("c4", "b = 2"),
    });
    first.store.set(filenameAtom, "inc.py");
    const firstResults = new Map<
      CellId,
      readonly [Protocol.ExecutionOutput, Protocol.Output]
    >();
    emitHtml(first.store, firstResults, c1, "<h1>First</h1>");
    emitHtml(first.store, firstResults, c3, "<h1>Second</h1>");
    first.store.set(collapseAllCellsAtom);

    const second = setupNotebook(stops, {
      c1: cell("c1", "mo.md('# First')"),
      c2: cell("c2", "a = 1"),
      c3: cell("c3", "mo.md('# Second')"),
      c4: cell("c4", "b = 2"),
    });
    second.store.set(filenameAtom, "inc.py");
    mountFollow(second.store);

    const secondResults = new Map<
      CellId,
      readonly [Protocol.ExecutionOutput, Protocol.Output]
    >();
    emitHtml(second.store, secondResults, c1, "<h1>First</h1>");
    expect(second.store.get(collapsedAtom)).toEqual(new Set([c1]));

    // User expands c1 before c3 finishes running
    second.store.set(expandCellAtom, { cellId: c1 });
    emitHtml(second.store, secondResults, c3, "<h1>Second</h1>");

    expect(second.store.get(collapsedAtom)).toEqual(new Set([c3]));
  });

  it("clears and updates storage on expandAll, showCellIfHidden, createCell, and deleteCells", () => {
    const [c1, c2, c3] = ["c1", "c2", "c3"].map(cellId);
    const nb = setupNotebook(stops, {
      c1: cell("c1", "mo.md('# One')"),
      c2: cell("c2", "a = 1"),
      c3: cell("c3", "mo.md('# Two')"),
      c4: cell("c4", "b = 2"),
    });
    nb.store.set(filenameAtom, "ops.py");
    mountFollow(nb.store);

    const results = new Map<
      CellId,
      readonly [Protocol.ExecutionOutput, Protocol.Output]
    >();
    emitHtml(nb.store, results, c1, "<h1>One</h1>");
    emitHtml(nb.store, results, c3, "<h1>Two</h1>");

    nb.store.set(collapseAllCellsAtom);
    expect(
      JSON.parse(
        window.localStorage.getItem("marimo:collapsed-headings:ops.py") ?? "[]",
      ),
    ).toEqual(["1:One#0", "1:Two#0"]);

    // Showing a hidden cell unfolds its section and updates storage
    nb.store.set(showCellIfHiddenAtom, { cellId: c2 });
    expect(
      JSON.parse(
        window.localStorage.getItem("marimo:collapsed-headings:ops.py") ?? "[]",
      ),
    ).toEqual(["1:Two#0"]);

    // Creating a cell under a collapsed section unfolds it and updates storage
    nb.store.set(createCellAtom, { after: c3, code: "c = 3" });
    expect(
      window.localStorage.getItem("marimo:collapsed-headings:ops.py"),
    ).toBeNull();

    // Deleting a collapsed header removes it from collapsedAtom and storage
    nb.store.set(collapseCellAtom, { cellId: c1 });
    expect(
      window.localStorage.getItem("marimo:collapsed-headings:ops.py"),
    ).not.toBeNull();
    nb.store.set(deleteCellsAtom, { cellIds: [c1] });
    expect(nb.store.get(collapsedAtom).has(c1)).toBe(false);
    expect(
      window.localStorage.getItem("marimo:collapsed-headings:ops.py"),
    ).toBeNull();

    // expandAll clears storage
    nb.store.set(collapseAllCellsAtom);
    expect(
      window.localStorage.getItem("marimo:collapsed-headings:ops.py"),
    ).not.toBeNull();
    nb.store.set(expandAllCellsAtom);
    expect(
      window.localStorage.getItem("marimo:collapsed-headings:ops.py"),
    ).toBeNull();
  });

  it("handles unnamed notebooks and filename updates", () => {
    const [c1, c2] = ["c1", "c2"].map(cellId);
    const nb = setupNotebook(stops, {
      c1: cell("c1", "mo.md('# Intro')"),
      c2: cell("c2", "x = 1"),
    });
    mountFollow(nb.store);

    const results = new Map<
      CellId,
      readonly [Protocol.ExecutionOutput, Protocol.Output]
    >();
    emitHtml(nb.store, results, c1, "<h1>Intro</h1>");

    // Unnamed notebook does not write to localStorage
    nb.store.set(collapseCellAtom, { cellId: c1 });
    expect(window.localStorage.length).toBe(0);

    // Naming an unnamed notebook saves existing collapsed headings
    nb.store.set(filenameAtom, "saved.py");
    expect(
      JSON.parse(
        window.localStorage.getItem("marimo:collapsed-headings:saved.py") ??
          "[]",
      ),
    ).toEqual(["1:Intro#0"]);

    // Renaming migrates saved headings
    nb.store.set(filenameAtom, "renamed.py");
    expect(
      window.localStorage.getItem("marimo:collapsed-headings:saved.py"),
    ).toBeNull();
    expect(
      JSON.parse(
        window.localStorage.getItem("marimo:collapsed-headings:renamed.py") ??
          "[]",
      ),
    ).toEqual(["1:Intro#0"]);
    expect(nb.store.get(layoutAtom).columns[0].folds.get(c1)).toEqual([c2]);
  });

  it("keeps the stored key aligned when an earlier duplicate heading shifts occurrence index", () => {
    const [c1, , c3] = ["c1", "c2", "c3"].map(cellId);
    const nb = setupNotebook(stops, {
      c1: cell("c1", "mo.md('## Setup')"),
      c2: cell("c2", "x = 1"),
      c3: cell("c3", "mo.md('## Setup')"),
    });
    nb.store.set(filenameAtom, "shift.py");
    mountFollow(nb.store);

    const results = new Map<
      CellId,
      readonly [Protocol.ExecutionOutput, Protocol.Output]
    >();
    emitHtml(nb.store, results, c3, "<h2>Setup</h2>");
    nb.store.set(collapseCellAtom, { cellId: c3 });
    expect(
      JSON.parse(
        window.localStorage.getItem("marimo:collapsed-headings:shift.py") ??
          "[]",
      ),
    ).toEqual(["2:Setup#0"]);

    // Earlier duplicate heading renders: c3 shifts from #0 to #1 without collapsing c1
    emitHtml(nb.store, results, c1, "<h2>Setup</h2>");
    expect(nb.store.get(collapsedAtom)).toEqual(new Set([c3]));
    expect(
      JSON.parse(
        window.localStorage.getItem("marimo:collapsed-headings:shift.py") ??
          "[]",
      ),
    ).toEqual(["2:Setup#1"]);
  });

  it("prunes stale keys when a collapsed heading is edited away, while preserving temporarily missing outlines", () => {
    const [c1, , c3] = ["c1", "c2", "c3"].map(cellId);
    const nb = setupNotebook(stops, {
      c1: cell("c1", "mo.md('# Intro')"),
      c2: cell("c2", "x = 1"),
      c3: cell("c3", "mo.md('# Second')"),
    });
    nb.store.set(filenameAtom, "edit.py");
    mountFollow(nb.store);

    const results = new Map<
      CellId,
      readonly [Protocol.ExecutionOutput, Protocol.Output]
    >();
    emitHtml(nb.store, results, c1, "<h1>Intro</h1>");
    emitHtml(nb.store, results, c3, "<h1>Second</h1>");
    nb.store.set(collapseCellAtom, { cellId: c1 });
    nb.store.set(collapseCellAtom, { cellId: c3 });

    // Temporarily missing output during re-run does not prune the saved key
    results.delete(c1);
    MockExecutions.seed(nb.store, [...results.values()]);
    expect(nb.store.get(collapsedAtom)).toEqual(new Set([c1, c3]));
    expect(
      JSON.parse(
        window.localStorage.getItem("marimo:collapsed-headings:edit.py") ??
          "[]",
      ),
    ).toEqual(["1:Intro#0", "1:Second#0"]);

    // Re-emitting the heading keeps it collapsed
    emitHtml(nb.store, results, c1, "<h1>Intro</h1>");
    expect(nb.store.get(collapsedAtom)).toEqual(new Set([c1, c3]));

    // Editing to a non-collapsible H4 heading prunes its saved key and uncollapses it
    emitHtml(nb.store, results, c1, "<h4>Intro</h4>");
    expect(nb.store.get(collapsedAtom)).toEqual(new Set([c3]));
    expect(
      JSON.parse(
        window.localStorage.getItem("marimo:collapsed-headings:edit.py") ??
          "[]",
      ),
    ).toEqual(["1:Second#0"]);

    // Editing a collapsed heading to plain markdown without headings also prunes its key
    emitHtml(nb.store, results, c3, "<p>Second</p>");
    expect(nb.store.get(collapsedAtom).size).toBe(0);
    expect(
      window.localStorage.getItem("marimo:collapsed-headings:edit.py"),
    ).toBeNull();
  });

  it("restores collapsed state for out-of-order duplicate heading arrivals", () => {
    window.localStorage.setItem(
      "marimo:collapsed-headings:ooo.py",
      JSON.stringify(["2:Setup#1"]),
    );

    const [c1, c2, c3] = ["c1", "c2", "c3"].map(cellId);
    const nb = setupNotebook(stops, {
      c1: cell("c1", "mo.md('## Setup')"),
      c2: cell("c2", "x = 1"),
      c3: cell("c3", "mo.md('## Setup')"),
      c4: cell("c4", "y = 2"),
    });
    nb.store.set(filenameAtom, "ooo.py");
    mountFollow(nb.store);

    const results = new Map<
      CellId,
      readonly [Protocol.ExecutionOutput, Protocol.Output]
    >();
    // Later duplicate renders first: temporarily gets #0 and does not collapse
    emitHtml(nb.store, results, c3, "<h2>Setup</h2>");
    expect(nb.store.get(collapsedAtom).size).toBe(0);

    // Earlier duplicate renders second: c3 shifts from #0 to #1 and collapses
    emitHtml(nb.store, results, c1, "<h2>Setup</h2>");
    expect(nb.store.get(collapsedAtom)).toEqual(new Set([c3]));
    expect(nb.visible()).toEqual([c1, c2, c3]);
  });

  it("syncs storage cleanly on rename when previousSaved is empty and on naming with collapsed headings", () => {
    // 1. Rename when previousSaved.size === 0 clears stale keys on nextFilename
    window.localStorage.setItem(
      "marimo:collapsed-headings:target.py",
      JSON.stringify(["1:Intro#0"]),
    );
    const [c1, , c3] = ["c1", "c2", "c3"].map(cellId);
    const renamed = setupNotebook(stops, {
      c1: cell("c1", "mo.md('# Intro')"),
      c2: cell("c2", "x = 1"),
    });
    renamed.store.set(filenameAtom, "source.py");
    mountFollow(renamed.store);

    const renamedResults = new Map<
      CellId,
      readonly [Protocol.ExecutionOutput, Protocol.Output]
    >();
    emitHtml(renamed.store, renamedResults, c1, "<h1>Intro</h1>");
    renamed.store.set(filenameAtom, "target.py");

    expect(
      window.localStorage.getItem("marimo:collapsed-headings:target.py"),
    ).toBeNull();
    expect(renamed.store.get(collapsedAtom).size).toBe(0);

    // 2. Naming an unnamed notebook when collapsed.size > 0 syncs with nextFilename
    window.localStorage.setItem(
      "marimo:collapsed-headings:named.py",
      JSON.stringify(["1:Other#0"]),
    );
    const unnamed = setupNotebook(stops, {
      c1: cell("c1", "mo.md('# Intro')"),
      c2: cell("c2", "x = 1"),
      c3: cell("c3", "mo.md('# Other')"),
      c4: cell("c4", "y = 2"),
    });
    mountFollow(unnamed.store);

    const unnamedResults = new Map<
      CellId,
      readonly [Protocol.ExecutionOutput, Protocol.Output]
    >();
    emitHtml(unnamed.store, unnamedResults, c1, "<h1>Intro</h1>");
    emitHtml(unnamed.store, unnamedResults, c3, "<h1>Other</h1>");
    unnamed.store.set(collapseCellAtom, { cellId: c1 });

    unnamed.store.set(filenameAtom, "named.py");
    expect(
      JSON.parse(
        window.localStorage.getItem("marimo:collapsed-headings:named.py") ??
          "[]",
      ),
    ).toEqual(["1:Intro#0"]);
    expect(unnamed.store.get(collapsedAtom)).toEqual(new Set([c1]));
  });
});
