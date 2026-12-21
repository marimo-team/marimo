/* Copyright 2026 Marimo. All rights reserved. */

import { python } from "@codemirror/lang-python";
import { forceParsing } from "@codemirror/language";
import { EditorSelection, EditorState } from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import { describe, expect, it, onTestFinished } from "vitest";
import { expandSelection, shrinkSelection } from "../expand-selection";

function setup(doc: string, selection: EditorSelection | { anchor: number }) {
  const view = new EditorView({
    doc,
    selection,
    extensions: [python(), EditorState.allowMultipleSelections.of(true)],
  });
  onTestFinished(() => view.destroy());
  const selected = () =>
    view.state.selection.ranges.map((r) => view.state.sliceDoc(r.from, r.to));
  const expandAll = () => {
    const seen: string[] = [];
    while (expandSelection(view)) {
      seen.push(selected()[0]);
    }
    return seen;
  };
  return { view, selected, expandAll };
}

describe("expandSelection / shrinkSelection", () => {
  // Each case: doc, cursor marker (first occurrence), expected selections
  const chains: [string, string, string[]][] = [
    [
      'def hello(who="world"): pass',
      "who",
      ["who", 'who="world"', '(who="world")', 'def hello(who="world"): pass'],
    ],
    [
      "f(g(x), y)",
      "x",
      ["x", "(x)", "g(x)", "g(x), y", "(g(x), y)", "f(g(x), y)"],
    ],
    ["f()", ")", [")", "()", "f()"]],
    ["a[1:n]", "1", ["1", "1:n", "[1:n]", "a[1:n]"]],
    // The opening bracket is not the node's first child here.
    [
      "from m import (a, b)",
      "a",
      ["a", "a, b", "(a, b)", "from m import (a, b)"],
    ],
    ["a[b[0]:]", "0", ["0", "[0]", "b[0]", "b[0]:", "[b[0]:]", "a[b[0]:]"]],
    [
      '{"k": [1, 2]}',
      "2",
      ["2", "1, 2", "[1, 2]", '"k": [1, 2]', '{"k": [1, 2]}'],
    ],
    ["[x for x in y]", "y", ["y", "x for x in y", "[x for x in y]"]],
    ['f("ab", x)', "b", ['"ab"', '"ab", x', '("ab", x)', 'f("ab", x)']],
    ["f('ab', x)", "b", ["'ab'", "'ab', x", "('ab', x)", "f('ab', x)"]],
    ['f"a{b}c"', "b", ["b", "{b}", 'f"a{b}c"']],
    // Unclosed brackets end in an error node, so they add no steps.
    ["f(x, y", "x", ["x", "(x, y", "f(x, y"]],
  ];

  it.each(chains)("%s from %s", (doc, marker, expected) => {
    const anchor = doc.indexOf(marker);
    const { view, selected, expandAll } = setup(doc, { anchor });

    expect(expandAll()).toEqual(expected);

    const back: string[] = [];
    while (shrinkSelection(view)) {
      back.push(selected()[0]);
    }
    expect(back).toEqual([...expected.slice(0, -1).toReversed(), ""]);
    expect(view.state.selection.main.head).toBe(anchor);
  });

  it("expands each cursor independently", () => {
    const { view, selected } = setup(
      "f(a, b) + g(c)",
      EditorSelection.create([
        EditorSelection.cursor(2),
        EditorSelection.cursor(12),
      ]),
    );

    expandSelection(view);
    expect(selected()).toEqual(["a", "c"]);
    expandSelection(view);
    expect(selected()).toEqual(["a, b", "(c)"]);
  });

  it("forgets the history when the selection moves", () => {
    const { view } = setup("f(x)", { anchor: 2 });
    expandSelection(view);
    view.dispatch({ selection: { anchor: 0 } });
    expect(shrinkSelection(view)).toBe(false);
  });

  // In `from m import (`, the opening bracket is not the node's first child.
  it.each([
    ["xs = [", "]"],
    ["from m import (", ")"],
  ])("expands a column selection quickly in %s ... %s", (start, end) => {
    const rows = 2000;
    const doc = `${start}\n${"    x,\n".repeat(rows)}${end}`;
    const { view, selected } = setup(
      doc,
      EditorSelection.create(
        Array.from({ length: rows }, (_, i) =>
          EditorSelection.cursor(doc.indexOf("x,") + i * "    x,\n".length),
        ),
      ),
    );
    // CodeMirror parses big docs lazily: without the full tree, expand misses
    // the list. Unlike ensureSyntaxTree, this also updates view.state.
    expect(forceParsing(view, doc.length, 10_000)).toBe(true);
    const before = view.state.selection;
    expandSelection(view);
    expect(selected().every((s) => s === "x")).toBe(true);

    const t0 = performance.now();
    expandSelection(view);
    const elapsed = performance.now() - t0;

    expect(selected()).toEqual([doc.slice(start.length, -1)]);
    // Searching every item for the opening bracket, once per range,
    // takes seconds here; the fix takes about 10 ms.
    expect(elapsed).toBeLessThan(500);
    shrinkSelection(view);
    shrinkSelection(view);
    expect(view.state.selection.eq(before)).toBe(true);
  });

  it("keeps the history forgotten after a failed shrink", () => {
    const { view, selected } = setup("f(x) + y", { anchor: 2 });
    expandSelection(view);
    view.dispatch({ selection: { anchor: 7 } });
    expect(shrinkSelection(view)).toBe(false);

    view.dispatch({ selection: { anchor: 2, head: 3 } });
    expect(shrinkSelection(view)).toBe(false);
    expect(selected()).toEqual(["x"]);
  });

  it("keeps the history forgotten after returning to the same selection", () => {
    const { view, selected } = setup("f(x) + y", { anchor: 2 });
    expandSelection(view);
    view.dispatch({ selection: { anchor: 7 } });
    view.dispatch({ selection: { anchor: 2, head: 3 } });
    expect(shrinkSelection(view)).toBe(false);
    expect(selected()).toEqual(["x"]);
  });

  it("forgets the history when the document changes", () => {
    const { view } = setup("f(x)", { anchor: 2 });
    expandSelection(view);
    view.dispatch({ changes: { from: 0, insert: "g" } });
    expect(shrinkSelection(view)).toBe(false);
  });

  // Known gap: lezer-python has no node for a string's quotes,
  // so its contents are skipped.
  it.fails("gap: selects a string's contents", () => {
    const { expandAll } = setup('f("ab", x)', { anchor: 3 });
    expect(expandAll()).toEqual([
      "ab",
      '"ab"',
      '"ab", x',
      '("ab", x)',
      'f("ab", x)',
    ]);
  });
});
