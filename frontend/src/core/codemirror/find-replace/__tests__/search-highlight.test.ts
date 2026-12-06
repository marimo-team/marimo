/* Copyright 2026 Marimo. All rights reserved. */
import { EditorState } from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import { afterEach, expect, it, vi } from "vitest";
import { mockIntersectionObservers } from "@/__mocks__/intersection-observer";
import { store } from "@/core/state/jotai";
import { searchHighlighter, searchState } from "../search-highlight";
import { findReplaceAtom } from "../state";

const views: EditorView[] = [];

afterEach(() => {
  for (const view of views.splice(0)) {
    view.destroy();
  }
  vi.unstubAllGlobals();
  store.set(findReplaceAtom, { type: "setRegex", regexp: false });
  store.set(findReplaceAtom, { type: "setIsOpen", isOpen: false });
  store.set(findReplaceAtom, { type: "setFind", find: "" });
});

function searchOfNewEditor() {
  return EditorState.create({ extensions: [searchState] }).field(searchState)
    .spec.search;
}

it("seeds an editor built while the panel is open with the current search", () => {
  store.set(findReplaceAtom, { type: "setFind", find: "needle" });
  store.set(findReplaceAtom, { type: "setIsOpen", isOpen: true });

  expect(searchOfNewEditor()).toBe("needle");
});

it("does not highlight a previous search in an editor built after the panel closed", () => {
  store.set(findReplaceAtom, { type: "setFind", find: "needle" });
  store.set(findReplaceAtom, { type: "setIsOpen", isOpen: false });

  expect(searchOfNewEditor()).toBe("");
});

it("dispatches only to visible editors and applies the latest query on return", () => {
  const observers = mockIntersectionObservers();
  const createView = () => {
    const view = new EditorView({
      parent: document.body,
      doc: "alpha beta gamma",
      extensions: [searchState, searchHighlighter],
    });
    views.push(view);
    return view;
  };
  const visible = createView();
  const offscreen = Array.from({ length: 20 }, createView);
  const [returning, touchingViewport] = offscreen;
  const [viewport] = observers;
  expect(viewport.observe).toHaveBeenCalledTimes(21);
  viewport.emit(visible.dom, true);
  viewport.emit(returning.dom, true);
  viewport.emit(returning.dom, false);
  viewport.emit(touchingViewport.dom, true, 0);
  const visibleDispatch = vi.spyOn(visible, "dispatch");
  const offscreenDispatches = offscreen.map((view) =>
    vi.spyOn(view, "dispatch"),
  );

  store.set(findReplaceAtom, { type: "setIsOpen", isOpen: true });
  for (const find of ["alpha", "beta", "g.mma"]) {
    store.set(findReplaceAtom, { type: "setFind", find });
  }
  store.set(findReplaceAtom, { type: "setRegex", regexp: true });

  expect(visibleDispatch).toHaveBeenCalledTimes(4);
  expect(visible.dom.querySelector(".cm-searchMatch")?.textContent).toBe(
    "gamma",
  );
  for (const dispatch of offscreenDispatches) {
    expect(dispatch).not.toHaveBeenCalled();
  }

  viewport.emit(returning.dom, true);
  expect(offscreenDispatches[0]).toHaveBeenCalledOnce();
  expect(returning.dom.querySelector(".cm-searchMatch")?.textContent).toBe(
    "gamma",
  );
  viewport.emit(returning.dom, false);

  store.set(findReplaceAtom, { type: "setIsOpen", isOpen: false });
  expect(visible.dom.querySelector(".cm-searchMatch")).toBeNull();
  expect(offscreenDispatches[0]).toHaveBeenCalledOnce();
  viewport.emit(returning.dom, true);
  expect(offscreenDispatches[0]).toHaveBeenCalledTimes(2);
  expect(returning.dom.querySelector(".cm-searchMatch")).toBeNull();

  store.set(findReplaceAtom, { type: "setIsOpen", isOpen: true });
  expect(returning.dom.querySelector(".cm-searchMatch")?.textContent).toBe(
    "gamma",
  );
  expect(visible.dom.querySelector(".cm-searchMatch")?.textContent).toBe(
    "gamma",
  );
});

it("unsubscribes a destroyed visible editor from viewport and query updates", () => {
  const observers = mockIntersectionObservers();
  const view = new EditorView({ extensions: [searchState, searchHighlighter] });
  const [viewport] = observers;
  viewport.emit(view.dom, true);
  const dispatch = vi.spyOn(view, "dispatch");

  view.destroy();
  viewport.emit(view.dom, true);
  store.set(findReplaceAtom, { type: "setIsOpen", isOpen: true });
  store.set(findReplaceAtom, { type: "setFind", find: "alpha" });

  expect(dispatch).not.toHaveBeenCalled();
  expect(viewport.unobserve).toHaveBeenCalledExactlyOnceWith(view.dom);
  expect(viewport.disconnect).toHaveBeenCalledOnce();
});
