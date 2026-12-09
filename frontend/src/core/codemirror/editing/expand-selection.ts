/* Copyright 2026 Marimo. All rights reserved. */

import { syntaxTree } from "@codemirror/language";
import {
  EditorSelection,
  type EditorState,
  type SelectionRange,
  type Text,
} from "@codemirror/state";
import type { Command, EditorView } from "@codemirror/view";
import { NodeProp, type SyntaxNode } from "@lezer/common";

// Selections before each expand, so shrink can retrace them.
// Reset whenever the doc or selection changed since the last expand.
const expansions = new WeakMap<
  EditorView,
  { doc: Text; last: EditorSelection; history: EditorSelection[] }
>();

const isCurrent = (view: EditorView) => {
  const entry = expansions.get(view);
  return entry?.doc === view.state.doc && entry.last.eq(view.state.selection)
    ? entry
    : undefined;
};

/** The node's closing bracket (its last child) and the matching opening bracket. */
function bracketPair(
  node: SyntaxNode,
): { open: SyntaxNode; close: SyntaxNode } | undefined {
  const close = node.lastChild;
  const openNames = close?.type.prop(NodeProp.openedBy);
  if (!close || !openNames) {
    return undefined;
  }
  for (let open = close.prevSibling; open; open = open.prevSibling) {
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
  const history = isCurrent(view)?.history ?? [];
  view.dispatch({ selection, scrollIntoView: true, userEvent: "select" });
  history.push(before);
  expansions.set(view, {
    doc: view.state.doc,
    last: view.state.selection,
    history,
  });
  return true;
};

export const shrinkSelection: Command = (view) => {
  const entry = isCurrent(view);
  const prev = entry?.history.pop();
  if (!entry || !prev) {
    return false;
  }
  view.dispatch({ selection: prev, scrollIntoView: true, userEvent: "select" });
  entry.last = view.state.selection;
  return true;
};
