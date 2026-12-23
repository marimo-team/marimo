/* Copyright 2026 Marimo. All rights reserved. */
import { seedEditor, initialEditorFixture } from "@/__mocks__/editor";
import { EditorView } from "@codemirror/view";
import { afterEach, expect, it, vi } from "vitest";
import { cellId } from "@/__tests__/branded";
import { editorMountScheduler } from "@/core/codemirror/editor-mount-scheduler";
import { store } from "@/core/state/jotai";
import { ensureCellEditorView, getCellEditorView } from "../cells";

const id = cellId("cell");
const view = new EditorView();

afterEach(() => {
  seedEditor(store, initialEditorFixture());
});

it("returns an editor only once it is built, and building is explicit", () => {
  const handle = { current: { editorView: null } } as {
    current: {
      editorView: EditorView | null;
    };
  };
  seedEditor(store, {
    ...initialEditorFixture(),
    cellIds: [id],
    cellHandles: { [id]: handle },
  });
  const build = vi.fn(() => {
    handle.current = { editorView: view };
  });
  const release = editorMountScheduler.register(id, build);

  expect(getCellEditorView(id)).toBeUndefined();
  expect(build).not.toHaveBeenCalled();

  expect(ensureCellEditorView(id)).toBe(view);
  expect(getCellEditorView(id)).toBe(view);
  expect(build).toHaveBeenCalledTimes(1);
  release();
});
