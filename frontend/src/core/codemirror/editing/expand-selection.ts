/* Copyright 2026 Marimo. All rights reserved. */

import { syntaxTree } from "@codemirror/language";
import {
  EditorSelection,
  type EditorState,
  type SelectionRange,
  StateEffect,
  StateField,
} from "@codemirror/state";
import type { Command } from "@codemirror/view";
import { NodeProp, type SyntaxNode } from "@lezer/common";

// Selections before each expand, so shrink can retrace them.
const setHistory = StateEffect.define<readonly EditorSelection[]>();

// Any other doc or selection change forgets the history for good.
const historyField = StateField.define<readonly EditorSelection[]>({
  create: () => [],
  update(history, tr) {
    for (const effect of tr.effects) {
      if (effect.is(setHistory)) {
        return effect.value;
      }
    }
    return tr.docChanged || !tr.newSelection.eq(tr.startState.selection)
      ? []
      : history;
  },
});

/** The node's closing bracket (its last child) and the matching opening bracket. */
function bracketPair(
  node: SyntaxNode,
): { open: SyntaxNode; close: SyntaxNode } | undefined {
  const close = node.lastChild;
  const openNames = close?.type.prop(NodeProp.openedBy);
  if (!close || !openNames) {
    return undefined;
  }
  // Search from the front: the opening bracket is the first child (`[x, y]`)
  // or follows a short prefix (`from m import (a, b)`, and `a[i]` before
  // @lezer/python 1.1.21). Searching back from `close` would visit every
  // item, for every range of a column selection in a long list.
  for (
    let open = node.firstChild;
    open && open.from < close.from;
    open = open.nextSibling
  ) {
    if (openNames.includes(open.name)) {
      return { open, close };
    }
  }
  return undefined;
}

/**
 * Like CodeMirror's `selectParentSyntax`, but a bracket pair adds two steps
 * before its node: the contents, then the brackets with their contents.
 * The syntax tree has no node for either, e.g. `(a, b)` has no node for `a, b`.
 * Adapted from `selectParentSyntax` in @codemirror/commands 6.11.1;
 * keep in sync when upgrading.
 */
function parentSyntaxRange(
  state: EditorState,
  range: SelectionRange,
): SelectionRange {
  const tree = syntaxTree(state);
  let stack = tree.resolveStack(range.from, 1);
  if (range.empty) {
    const stackBefore = tree.resolveStack(range.from, -1);
    if (
      stackBefore.node.from >= stack.node.from &&
      stackBefore.node.to <= stack.node.to
    ) {
      stack = stackBefore;
    }
  }
  const isLarger = ([from, to]: [number, number]) =>
    from <= range.from &&
    to >= range.to &&
    (from < range.from || to > range.to);

  for (let cur: typeof stack | null = stack; cur; cur = cur.next) {
    const { node } = cur;
    const candidates: [number, number][] = [];
    const brackets = bracketPair(node);
    if (brackets) {
      candidates.push(
        [brackets.open.to, brackets.close.from],
        [brackets.open.from, brackets.close.to],
      );
    }
    // The root node is never selected, as in selectParentSyntax.
    if (cur.next) {
      candidates.push([node.from, node.to]);
    }
    const found = candidates.find(isLarger);
    if (found) {
      return EditorSelection.undirectionalRange(found[0], found[1]);
    }
  }
  return range;
}

export const expandSelection: Command = (view) => {
  const before = view.state.selection;
  const selection = EditorSelection.create(
    before.ranges.map((range) => parentSyntaxRange(view.state, range)),
    before.mainIndex,
  );
  if (selection.eq(before)) {
    return false;
  }
  if (view.state.field(historyField, false) === undefined) {
    view.dispatch({ effects: StateEffect.appendConfig.of(historyField) });
  }
  view.dispatch({
    selection,
    effects: setHistory.of([...view.state.field(historyField), before]),
    scrollIntoView: true,
    userEvent: "select",
  });
  return true;
};

export const shrinkSelection: Command = (view) => {
  const history = view.state.field(historyField, false) ?? [];
  const prev = history.at(-1);
  if (!prev) {
    return false;
  }
  view.dispatch({
    selection: prev,
    effects: setHistory.of(history.slice(0, -1)),
    scrollIntoView: true,
    userEvent: "select",
  });
  return true;
};
