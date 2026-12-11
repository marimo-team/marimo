/* Copyright 2026 Marimo. All rights reserved. */
import {
  editorFixtureAtom,
  seedEditor,
  initialEditorFixture,
} from "@/__mocks__/editor";
import { EditorState } from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cellId } from "@/__tests__/branded";
import type { CellHandle } from "@/components/editor/notebook-cell";

import type { CellId } from "@/core/cells/ids";
import { createCell } from "@/__mocks__/editor";

import { store } from "@/core/state/jotai";
import { cellIdState } from "../../config/extension";
import { editorMountScheduler } from "../../editor-mount-scheduler";
import { findNext, findPrev, getMatches, replaceAll } from "../navigate";
import { findReplaceAtom } from "../state";

const { writes } = vi.hoisted(() => ({ writes: vi.fn() }));
vi.mock("@/core/cells/actions", async () => {
  const { atom } = await import("jotai");
  return {
    setCellCodeAtom: atom(null, (_get, _set, update) => writes(update)),
  };
});

/** Follow the document, as the real action does. */
function writeToNotebook({ cellId, code }: { cellId: CellId; code: string }) {
  const notebook = store.get(editorFixtureAtom);
  seedEditor(store, {
    ...notebook,
    cells: new Map([
      ...notebook.cells,
      [cellId, createCell({ id: cellId, code })],
    ]),
  });
}

const withoutEditor: CellHandle = { editorView: null };

function setNotebook(cells: [CellId, string, CellHandle | null][]) {
  seedEditor(store, {
    ...initialEditorFixture(),
    cellIds: cells.map(([id]) => id),
    cells: new Map(cells.map(([id, code]) => [id, createCell({ id, code })])),
    cellHandles: Object.fromEntries(
      cells.map(([id, , handle]) => [id, { current: handle }]),
    ),
  });
}

beforeEach(() => {
  writes.mockImplementation(writeToNotebook);
});

afterEach(() => {
  writes.mockReset();
  seedEditor(store, initialEditorFixture());
  store.set(findReplaceAtom, { type: "clearCurrentView" });
  store.set(findReplaceAtom, { type: "setRegex", regexp: false });
});

it("counts matches in cells without editors and builds only the navigation target", () => {
  const [a, b, c] = [cellId("a"), cellId("b"), cellId("c")];
  setNotebook([
    [a, "x = 1", withoutEditor],
    [b, 'mo.md(r"""needle""")', withoutEditor],
    [c, "needle = 2", withoutEditor],
  ]);
  const views = [
    new EditorView({ doc: "needle", extensions: cellIdState.of(b) }),
    new EditorView({ doc: "needle = 2", extensions: cellIdState.of(c) }),
  ];
  const [view, otherView] = views;
  const build = vi.fn(() => {
    store.get(editorFixtureAtom).cellHandles[b].current = {
      editorView: view,
    };
  });
  const buildOther = vi.fn(() => {
    store.get(editorFixtureAtom).cellHandles[c].current = {
      editorView: otherView,
    };
  });
  editorMountScheduler.register(b, build);
  editorMountScheduler.register(c, buildOther);
  store.set(findReplaceAtom, { type: "setFind", find: "n[e]+dle" });
  store.set(findReplaceAtom, { type: "setRegex", regexp: true });

  expect(getMatches()).toEqual({
    count: 2,
    position: new Map([
      [b, new Map([["0:6", 0]])],
      [c, new Map([["0:6", 1]])],
    ]),
  });
  expect(build).not.toHaveBeenCalled();
  expect(buildOther).not.toHaveBeenCalled();
  expect(findNext()).toMatchObject({ from: 0, to: 6 });
  expect(store.get(findReplaceAtom).currentView?.cellId).toBe(b);
  expect(build).toHaveBeenCalledOnce();
  expect(buildOther).not.toHaveBeenCalled();

  expect(findNext()).toMatchObject({ from: 0, to: 6 });
  expect(store.get(findReplaceAtom).currentView?.cellId).toBe(c);
  expect(buildOther).toHaveBeenCalledOnce();
  expect(findPrev()).toMatchObject({ from: 0, to: 6 });
  expect(store.get(findReplaceAtom).currentView?.cellId).toBe(b);
  expect(build).toHaveBeenCalledOnce();
  for (const editor of views) {
    editor.destroy();
  }
});

it("moves past a match whose editor cannot be built", () => {
  const [stuck, buildable] = [cellId("stuck"), cellId("buildable")];
  setNotebook([
    [stuck, "needle = 1", withoutEditor],
    [buildable, "needle = 2", withoutEditor],
  ]);
  const view = new EditorView({
    state: EditorState.create({
      doc: "needle = 2",
      extensions: cellIdState.of(buildable),
    }),
  });
  editorMountScheduler.register(buildable, () => {
    store.get(editorFixtureAtom).cellHandles[buildable].current = {
      editorView: view,
    };
  });
  store.set(findReplaceAtom, { type: "setFind", find: "needle" });

  expect(findNext()).toMatchObject({ from: 0, to: 6 });
  expect(store.get(findReplaceAtom).currentView?.cellId).toBe(buildable);
  view.destroy();
});

it("ignores cells that are not on the page", () => {
  const [visible, folded] = [cellId("visible"), cellId("folded")];
  setNotebook([
    [visible, "needle = 1", withoutEditor],
    [folded, "needle = 2", null],
  ]);
  store.set(findReplaceAtom, { type: "setFind", find: "needle" });
  store.set(findReplaceAtom, { type: "setReplace", replace: "found" });

  expect(getMatches()).toMatchObject({ count: 1 });
  replaceAll();
  expect(writes).toHaveBeenCalledExactlyOnceWith({
    cellId: visible,
    code: "found = 1",
  });
});

it("replaces and undoes matches in markdown without building its editor", () => {
  const id = cellId("markdown");
  const code = 'mo.md(r"""needle""")';
  setNotebook([[id, code, withoutEditor]]);
  const build = vi.fn();
  const release = editorMountScheduler.register(id, build);
  store.set(findReplaceAtom, { type: "setFind", find: "(need)le" });
  store.set(findReplaceAtom, { type: "setRegex", regexp: true });
  store.set(findReplaceAtom, { type: "setReplace", replace: "$1ed" });

  const undo = replaceAll();
  expect(writes).toHaveBeenLastCalledWith({
    cellId: id,
    code: expect.stringContaining("needed"),
  });
  expect(getMatches()).toMatchObject({ count: 0 });
  expect(typeof undo).toBe("function");
  if (undo) {
    undo();
  }
  expect(writes).toHaveBeenLastCalledWith({ cellId: id, code });
  expect(getMatches()).toMatchObject({ count: 1 });
  expect(build).not.toHaveBeenCalled();
  release();
});
