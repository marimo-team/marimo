/* Copyright 2026 Marimo. All rights reserved. */

import { act, fireEvent, render, screen } from "@testing-library/react";
import { createStore, Provider, useAtomValue } from "jotai";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { MockNotebook } from "@/__mocks__/notebook";
import { cellId } from "@/__tests__/branded";
import { HtmlOutput } from "@/components/editor/output/HtmlOutput";
import { cellIdsAtom, notebookAtom, notebookOutline } from "@/core/cells/cells";
import type { CellId } from "@/core/cells/ids";
import { cellOutlineAtom, cellOutputAtom } from "@/core/executions";
import { useCellOutput } from "@/core/executions/hooks";
import { FloatingOutline } from "../floating-outline";

vi.mock("@/core/mode", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/core/mode")>()),
  getInitialAppMode: () => "read",
}));

const first = cellId("first");
const second = cellId("second");

function Output({ id }: { id: CellId }) {
  const output = useCellOutput(id);
  return (
    <div data-testid={id}>
      {typeof output?.data === "string" && (
        <HtmlOutput html={output.data} alwaysSanitizeHtml={false} />
      )}
    </div>
  );
}

function Notebook() {
  const ids = useAtomValue(cellIdsAtom);
  return (
    <>
      <FloatingOutline />
      {ids.map((id) => (
        <Output key={id} id={id} />
      ))}
    </>
  );
}

function mountOutline(firstHtml: string, secondHtml = "") {
  const store = createStore();
  store.set(
    notebookAtom,
    MockNotebook.notebookState({ cellData: { [first]: {}, [second]: {} } }),
  );
  const executions = (a: string, b: string, elapsedMs = 1500) => {
    const execution = MockExecutions.took(first, elapsedMs);
    return [
      [
        execution,
        MockExecutions.output(execution, {
          mimetype: "text/markdown",
          data: a,
        }),
      ],
      MockExecutions.shown(second, { mimetype: "text/html", data: b }),
    ];
  };
  const replica = MockExecutions.seed(store, executions(firstHtml, secondHtml));

  const view = render(
    <Provider store={store}>
      <Notebook />
    </Provider>,
  );

  return {
    store,
    unmount: view.unmount,
    async show(a: string, b = secondHtml, elapsedMs = 1500) {
      const next = MockExecutions.inputs(executions(a, b, elapsedMs));
      await act(() => {
        store.set(replica.executionsAtom, next.executions);
        store.set(replica.resultsAtom, next.results);
      });
    },
    async moveSecondBeforeFirst() {
      await act(() => {
        store.set(notebookAtom, (state) => ({
          ...state,
          cellIds: [second, first],
        }));
      });
    },
  };
}

function trackPageSearches() {
  const cssAll = vi.spyOn(document, "querySelectorAll");
  const css = vi.spyOn(document, "querySelector");
  const id = vi.spyOn(document, "getElementById");
  const xpath = vi.spyOn(document, "evaluate");

  return (expected: number) => {
    expect(cssAll.mock.calls.length + css.mock.calls.length).toBe(expected);
    expect(id).not.toHaveBeenCalled();
    expect(xpath).not.toHaveBeenCalled();
    cssAll.mockClear();
    css.mockClear();
  };
}

const observers: TestIntersectionObserver[] = [];

class TestIntersectionObserver extends IntersectionObserver {
  private notify: IntersectionObserverCallback;

  public constructor(notify: IntersectionObserverCallback) {
    super(notify);
    this.notify = notify;
    observers.push(this);
  }

  public override observe = vi.fn<(element: Element) => void>();
  public override disconnect = vi.fn();

  public emit(changes: [Element, boolean][]) {
    this.notify(
      changes.map(([target, isIntersecting]) => {
        const bounds = target.getBoundingClientRect();
        return {
          target,
          isIntersecting,
          boundingClientRect: bounds,
          intersectionRect: bounds,
          rootBounds: null,
          intersectionRatio: isIntersecting ? 1 : 0,
          time: 0,
        };
      }),
      this,
    );
  }
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  observers.length = 0;
});

describe("floating outline", () => {
  it("reuses heading values and targets after a timestamp-only rerun", async () => {
    vi.stubGlobal("IntersectionObserver", TestIntersectionObserver);
    const html = "<h1>First</h1><h2>Second</h2>";
    const expectSearches = trackPageSearches();
    const { store, show } = mountOutline(html);
    expectSearches(1);

    const initialOutput = store.get(cellOutputAtom(first));
    const initialCell = store.get(cellOutlineAtom(first));
    const initialNotebook = store.get(notebookOutline);
    const parseHtml = vi.spyOn(DOMParser.prototype, "parseFromString");
    const heading = screen.getByText("Second", { selector: "h2" });
    const button = screen.getByRole("button", { name: "Second" });
    const [observer] = observers;

    await show(html, "", 3000);

    expect(store.get(cellOutputAtom(first))).toEqual({
      ...initialOutput,
      timestamp: Date.parse(MockExecutions.T0) / 1000 + 3,
    });
    expect(store.get(cellOutlineAtom(first))).toBe(initialCell);
    expect(store.get(notebookOutline)).toBe(initialNotebook);
    expect(parseHtml).not.toHaveBeenCalled();
    expect(screen.getByText("Second", { selector: "h2" })).toBe(heading);
    expect(observers).toEqual([observer]);
    expectSearches(0);

    fireEvent.mouseEnter(button);
    act(() => button.focus());
    await act(() => observer.emit([[heading, true]]));
    expect(button).toHaveClass("bg-foreground");
    expectSearches(0);

    await show(`${html}<p>New paragraph</p>`);
    expect(screen.getByText("New paragraph")).toBeInTheDocument();
    expect(store.get(cellOutlineAtom(first))).toBe(initialCell);
    expect(store.get(notebookOutline)).toBe(initialNotebook);
    expect(observers).toEqual([observer]);
    expectSearches(0);
  });

  it("refreshes navigation and active tracking after an identical subtree replacement", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("IntersectionObserver", TestIntersectionObserver);
    const expectSearches = trackPageSearches();
    const { store, unmount } = mountOutline(
      "<h2><em>Results</em></h2>",
      "<h2><em>Results</em></h2>",
    );
    expectSearches(1);

    const initial = store.get(notebookOutline);
    const [firstHeading, oldHeading] = screen
      .getAllByText("Results", {
        selector: "h2 em",
      })
      .map((label) => label.parentElement!);
    const oldScroll = vi.fn();
    oldHeading.scrollIntoView = oldScroll;
    const replacement = document.createElement("h2");
    replacement.innerHTML = oldHeading.innerHTML;
    const newScroll = vi.fn();
    replacement.scrollIntoView = newScroll;
    const wrapper = document.createElement("section");
    wrapper.append(replacement);
    const [oldObserver] = observers;
    const [firstButton, secondButton] = screen.getAllByRole("button");
    fireEvent.mouseEnter(secondButton);
    const [, secondLink] = screen.getAllByRole("link");
    act(() => secondLink.focus());
    act(() => oldObserver.emit([[firstHeading, true]]));
    expect(firstButton).toHaveClass("bg-foreground");
    expectSearches(0);

    await act(async () => oldHeading.replaceWith(wrapper));

    expect(store.get(notebookOutline)).toBe(initial);
    expectSearches(1);
    const [, newObserver] = observers;
    expect(oldObserver.disconnect).toHaveBeenCalledOnce();
    expect(newObserver.observe.mock.calls.flat()).toEqual([
      firstHeading,
      replacement,
    ]);
    expect(secondLink).toHaveFocus();

    fireEvent.click(secondButton);
    fireEvent.click(secondLink);
    fireEvent.keyDown(secondLink, { key: "Enter" });
    expect(newScroll).toHaveBeenCalledTimes(3);
    expect(oldScroll).not.toHaveBeenCalled();

    act(() => newObserver.emit([[replacement, true]]));
    act(() => oldObserver.emit([[firstHeading, true]]));
    expect(secondButton).toHaveClass("bg-foreground");
    expect(secondLink).toHaveClass("text-accent-foreground");
    expect(firstButton).not.toHaveClass("bg-foreground");
    expectSearches(0);

    unmount();
    expect(newObserver.disconnect).toHaveBeenCalledOnce();
    await act(() => replacement.remove());
    expectSearches(0);
  });

  it("uses the same exact, ordered targets for navigation and active tracking", () => {
    vi.useFakeTimers();
    vi.stubGlobal("IntersectionObserver", TestIntersectionObserver);
    const expectSearches = trackPageSearches();
    mountOutline(
      `
        <marimo-tabs><h2>Results</h2><h2 id="1:&quot;shared">Hidden</h2></marimo-tabs>
        <h2>Early Results</h2>
        <h2>Results</h2>
        <h3>Results</h3>
        <h2><em>Results</em></h2>
        <h3>The painter's <em>"Study"</em></h3>
        <h2 id="1:&quot;shared">First ID</h2>
        <h3 id="1:&quot;shared">Second ID</h3>
      `,
    );
    expectSearches(1);

    const names = [
      "Early Results",
      "Results",
      "Results",
      "Results",
      `The painter's "Study"`,
      "First ID",
      "Second ID",
    ];
    const [, , ...targets] = screen
      .getByTestId(first)
      .querySelectorAll("h2, h3");
    const buttons = screen.getAllByRole("button");
    fireEvent.mouseEnter(buttons[0]);
    fireEvent.focus(buttons[0]);
    const links = screen.getAllByRole("link");
    const [observer] = observers;

    expect(buttons.map((button) => button.getAttribute("aria-label"))).toEqual(
      names,
    );
    expect(links.map((link) => link.textContent?.trim())).toEqual(names);
    expect(links[3].querySelector("em")).toHaveTextContent("Results");
    expect(observer?.observe.mock.calls.flat()).toEqual(targets);

    const scrolls = targets.map((target) => {
      const scroll = vi.fn();
      target.scrollIntoView = scroll;
      return scroll;
    });
    let previous: Element | undefined;
    for (const [index, target] of targets.entries()) {
      const scroll = scrolls[index];
      fireEvent.click(buttons[index]);
      fireEvent.click(links[index]);
      fireEvent.keyDown(links[index], { key: "Enter" });
      expect(scroll).toHaveBeenCalledTimes(3);
      expect(scroll).toHaveBeenLastCalledWith({
        behavior: "smooth",
        block: "start",
      });

      const changes: [Element, boolean][] = [[target, true]];
      if (previous) {
        changes.push([previous, false]);
      }
      act(() => observer?.emit(changes));
      expect(
        links.filter((link) =>
          link.classList.contains("text-accent-foreground"),
        ),
      ).toEqual([links[index]]);
      expect(
        buttons.filter((button) => button.classList.contains("bg-foreground")),
      ).toEqual([buttons[index]]);
      previous = target;
    }
    expect(scrolls.map((scroll) => scroll.mock.calls.length)).toEqual(
      names.map(() => 3),
    );
    expectSearches(0);
  });

  it.each([
    { count: 0, role: "link" },
    { count: 100, role: "button" },
  ])(
    "resolves added, renamed, reordered, and removed headings in one pass with $count extra headings",
    async ({ count, role }) => {
      vi.stubGlobal("IntersectionObserver", TestIntersectionObserver);
      const extra = Array.from({ length: count }, (_, i) => `Extra ${i}`);
      const extraHtml = extra.map((name) => `<h4>${name}</h4>`).join("");
      const shared =
        '<h2 id="shared">First ID</h2><h2 id="shared">Second ID</h2>';
      const expectSearches = trackPageSearches();
      const notebook = mountOutline(`<h1>Initial</h1>${extraHtml}`, shared);
      const expectOrder = (expected: string[]) => {
        const names = screen
          .getAllByRole("button")
          .map((button) => button.getAttribute("aria-label"));
        const targets = observers.at(-1)?.observe.mock.calls.flat();
        expect(names).toEqual(expected);
        expect(targets?.map((target) => target.textContent)).toEqual(expected);
      };

      expectSearches(1);
      expectOrder(["Initial", ...extra, "First ID", "Second ID"]);
      fireEvent.mouseEnter(screen.getByRole("button", { name: "Second ID" }));
      const focused = screen.getByRole(role, { name: "Second ID" });
      act(() => focused.focus());

      await notebook.show(`<h1>Renamed</h1><h2>Added</h2>${extraHtml}`);
      expectSearches(1);
      expectOrder(["Renamed", "Added", ...extra, "First ID", "Second ID"]);
      expect(focused).toHaveFocus();

      await notebook.moveSecondBeforeFirst();
      expectSearches(1);
      expectOrder(["First ID", "Second ID", "Renamed", "Added", ...extra]);

      await notebook.show(`<h1>Renamed</h1>${extraHtml}`);
      expectSearches(1);
      expectOrder(["First ID", "Second ID", "Renamed", ...extra]);
      expect(screen.getByRole(role, { name: "Second ID" })).toBe(focused);
      expect(focused).toHaveFocus();
    },
  );
});
