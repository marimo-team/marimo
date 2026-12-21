/* Copyright 2026 Marimo. All rights reserved. */
import { act, render } from "@testing-library/react";
import { Provider } from "jotai";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { cellId } from "@/__tests__/branded";
import type { CellId } from "@/core/cells/ids";
import { initialModeAtom } from "@/core/mode";
import {
  activeNotebookFrameAtom,
  activeNotebookReplicaAtom,
} from "@/core/session/active-notebook";
import { store } from "@/core/state/jotai";
import { visibleForTesting } from "../lazy-mount";
import { OutputCellContext } from "../output-cell";
import { renderHTML } from "../RenderHTML";

const HTML = { mimetype: "text/html", data: "<p>out</p>" };
const restored = (id: string) =>
  MockExecutions.shown(id, HTML, { run_id: null, runtime_id: null });
const live = (id: string) => MockExecutions.shown(id, HTML);

const ELEMENT = "<marimo-probe-lazy></marimo-probe-lazy>";

let observed: Element[] = [];
let onIntersect: IntersectionObserverCallback = () => undefined;
let idleQueue: Array<(deadline: IdleDeadline) => void> = [];
let clock = 0;
let rectTop = 0;

function renderOutput(cell: CellId, children: ReactNode) {
  return render(
    <Provider store={store}>
      <OutputCellContext value={cell}>{children}</OutputCellContext>
    </Provider>,
  );
}

function intersect(target: Element) {
  onIntersect(
    [{ target, isIntersecting: true } as IntersectionObserverEntry],
    {} as IntersectionObserver,
  );
}

/** Runs idle callbacks, 50 ms apart, as a quiet page would. */
function runIdle(limit = 100) {
  for (let i = 0; i < limit && idleQueue.length > 0; i++) {
    const callback = idleQueue.shift();
    clock += 50;
    act(() => {
      callback?.({ didTimeout: false, timeRemaining: () => 50 });
    });
  }
}

describe("LazyRestored", () => {
  beforeEach(() => {
    store.set(initialModeAtom, "edit");
    MockExecutions.seed(store, [restored("a"), live("b")]);
    visibleForTesting.reset();
    observed = [];
    idleQueue = [];
    clock = 0;
    rectTop = 5000;
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(callback: IntersectionObserverCallback) {
          onIntersect = callback;
        }
        observe(element: Element) {
          observed.push(element);
        }
        unobserve(element: Element) {
          observed = observed.filter((e) => e !== element);
        }
        disconnect() {
          observed = [];
        }
      },
    );
    vi.stubGlobal("requestIdleCallback", (callback: () => void) => {
      idleQueue.push(callback);
      return idleQueue.length;
    });
    vi.spyOn(performance, "now").mockImplementation(() => clock);
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
      () =>
        ({
          top: rectTop,
          bottom: rectTop + 400,
          width: 800,
          height: 400,
        }) as DOMRect,
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    store.set(activeNotebookReplicaAtom, null);
    store.set(activeNotebookFrameAtom, null);
  });

  it("defers a restored marimo element far from the viewport", () => {
    const { container } = renderOutput(
      cellId("a"),
      renderHTML({ html: `<p>text</p>${ELEMENT}`, alwaysSanitizeHtml: false }),
    );
    expect(container.querySelector("marimo-probe-lazy")).toBeNull();
    expect(container.querySelector(".marimo-lazy-placeholder")).not.toBeNull();
    // Static HTML around it still renders.
    expect(container.querySelector("p")?.textContent).toBe("text");
  });

  it("mounts the element when it nears the viewport", () => {
    const { container } = renderOutput(
      cellId("a"),
      renderHTML({ html: ELEMENT, alwaysSanitizeHtml: false }),
    );
    const placeholder = container.querySelector(".marimo-lazy-placeholder");
    expect(observed).toEqual([placeholder]);

    act(() => intersect(placeholder as Element));
    expect(container.querySelector("marimo-probe-lazy")).not.toBeNull();
    expect(container.querySelector(".marimo-lazy-placeholder")).toBeNull();
    expect(observed).toEqual([]);
  });

  it("mounts a restored element near the viewport right away", () => {
    rectTop = 100;
    const { container } = renderOutput(
      cellId("a"),
      renderHTML({ html: ELEMENT, alwaysSanitizeHtml: false }),
    );
    expect(container.querySelector("marimo-probe-lazy")).not.toBeNull();
    expect(observed).toEqual([]);
  });

  it.each([
    "<marimo-sidebar>Sidebar</marimo-sidebar>",
    "<marimo-probe-lazy><div><marimo-sidebar>Sidebar</marimo-sidebar></div></marimo-probe-lazy>",
  ])("keeps an offscreen sidebar mounted across cell remounts: %s", (html) => {
    for (let i = 0; i < 2; i++) {
      const { container, unmount } = renderOutput(
        cellId("a"),
        renderHTML({ html, alwaysSanitizeHtml: false }),
      );
      expect(container.querySelector("marimo-sidebar")?.textContent).toBe(
        "Sidebar",
      );
      expect(container.querySelector(".marimo-lazy-placeholder")).toBeNull();
      expect(observed).toEqual([]);
      unmount();
    }
  });

  it("does not defer the output of a cell that ran", () => {
    const { container } = renderOutput(
      cellId("b"),
      renderHTML({ html: ELEMENT, alwaysSanitizeHtml: false }),
    );
    expect(container.querySelector("marimo-probe-lazy")).not.toBeNull();
    expect(observed).toEqual([]);
  });

  it("mounts deferred elements once the page is idle", () => {
    const { container } = renderOutput(
      cellId("a"),
      renderHTML({
        html: `<div>${ELEMENT}</div><div>${ELEMENT}</div><div>${ELEMENT}</div>`,
        alwaysSanitizeHtml: false,
      }),
    );
    expect(container.querySelectorAll(".marimo-lazy-placeholder")).toHaveLength(
      3,
    );

    runIdle();
    expect(container.querySelectorAll("marimo-probe-lazy")).toHaveLength(3);
    expect(container.querySelector(".marimo-lazy-placeholder")).toBeNull();
    expect(idleQueue).toEqual([]);
  });

  it("mounts a deferred element when its cell runs", () => {
    const { container } = renderOutput(
      cellId("a"),
      renderHTML({ html: ELEMENT, alwaysSanitizeHtml: false }),
    );
    expect(container.querySelector("marimo-probe-lazy")).toBeNull();

    act(() => {
      MockExecutions.seed(store, [restored("a"), live("a"), live("b")]);
    });
    expect(container.querySelector("marimo-probe-lazy")).not.toBeNull();
  });
});
