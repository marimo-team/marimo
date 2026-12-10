/* Copyright 2026 Marimo. All rights reserved. */
import { seedEditor } from "@/__mocks__/editor";

import { act, fireEvent, render, screen } from "@testing-library/react";
import { createStore, Provider, useAtomValue } from "jotai";
import { afterEach, describe, expect, it, vi } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { mockIntersectionObservers } from "@/__mocks__/intersection-observer";
import { MockNotebook } from "@/__mocks__/notebook";
import { cellId } from "@/__tests__/branded";
import { OutputArea } from "@/components/editor/Output";
import { cellIdsAtom, notebookOutline } from "@/core/cells/cells";
import type { CellId } from "@/core/cells/ids";
import { cellOutlineAtom, cellOutputAtom } from "@/core/executions";
import { useCellOutput } from "@/core/executions/hooks";
import OutlinePanel from "../../outline-panel";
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
      <OutputArea
        cellId={id}
        output={output}
        stale={false}
        loading={false}
        allowExpand={false}
      />
    </div>
  );
}

function Notebook({
  folded,
  showPanel,
}: {
  folded?: CellId;
  showPanel?: boolean;
}) {
  const ids = useAtomValue(cellIdsAtom);
  return (
    <>
      <FloatingOutline />
      {showPanel && <OutlinePanel />}
      {ids
        .filter((id) => id !== folded)
        .map((id) => (
          <Output key={id} id={id} />
        ))}
    </>
  );
}

function mountOutline(
  firstHtml: string,
  secondHtml = "",
  options: { showPanel?: boolean; folded?: CellId } = {},
) {
  const store = createStore();
  seedEditor(
    store,
    MockNotebook.notebookState({ cells: { [first]: {}, [second]: {} } }),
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

  const notebook = (props: typeof options) => (
    <Provider store={store}>
      <Notebook {...props} />
    </Provider>
  );
  const view = render(notebook(options));

  return {
    store,
    unmount: view.unmount,
    async rerender(props: typeof options) {
      await act(() => view.rerender(notebook(props)));
    },
    async show(a: string, b = secondHtml, elapsedMs = 1500) {
      const next = MockExecutions.inputs(executions(a, b, elapsedMs));
      await act(() => {
        store.set(replica.executionsAtom, next.executions);
        store.set(replica.resultsAtom, next.results);
      });
    },
    async moveSecondBeforeFirst() {
      await act(() => {
        seedEditor(store, (state) => ({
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

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("floating outline", () => {
  it("keeps duplicate targets with their output when a cell folds", async () => {
    const observers = mockIntersectionObservers();
    vi.useFakeTimers();
    const chrome = document.createElement("section");
    chrome.innerHTML = '<h2>Results</h2><h2 id="results">Chrome</h2>';
    document.body.append(chrome);
    try {
      const html = '<h2>Results</h2><h2 id="results">With ID</h2>';
      const expectSearches = trackPageSearches();
      const notebook = mountOutline(html, html, { folded: first });
      expectSearches(1);
      const [textTarget, idTarget] = screen
        .getByTestId(second)
        .querySelectorAll("h2");
      expect(observers[0].observe.mock.calls.flat()).toEqual([
        textTarget,
        idTarget,
      ]);

      const [, , textButton, idButton] = screen.getAllByRole("button");
      textTarget.scrollIntoView = vi.fn();
      idTarget.scrollIntoView = vi.fn();
      fireEvent.click(textButton);
      fireEvent.click(idButton);
      expect(textTarget.scrollIntoView).toHaveBeenCalledOnce();
      expect(idTarget.scrollIntoView).toHaveBeenCalledOnce();
      act(() => observers[0].emit(idTarget, true));
      expect(idButton).toHaveClass("bg-foreground");
      expect(screen.getAllByRole("button")[1]).not.toHaveClass("bg-foreground");
      expectSearches(0);

      await notebook.rerender({});
      expectSearches(1);
      const firstTargets = screen.getByTestId(first).querySelectorAll("h2");
      expect(observers[1].observe.mock.calls.flat()).toEqual([
        ...firstTargets,
        textTarget,
        idTarget,
      ]);
      expect(idButton).toHaveClass("bg-foreground");
    } finally {
      chrome.remove();
    }
  });

  it("ignores rich outline labels that repeat a heading ID inside an output", async () => {
    const observers = mockIntersectionObservers();
    const expectSearches = trackPageSearches();
    mountOutline(
      '<h1 id="chapter-1"><em id="chapter-1">Heading</em></h1>',
      "",
      {
        showPanel: true,
      },
    );
    expectSearches(1);
    const heading = screen.getByRole("heading", { name: "Heading" });
    const link = screen.getByRole("link", { name: "Heading" });
    expect(link.querySelector("em")).toHaveAttribute("id", "chapter-1");
    const list = link.parentElement!;
    // mo.outline() can place the same rich labels inside the source output.
    const embeddedList = list.cloneNode(true);
    await act(() => {
      heading.before(embeddedList);
    });
    expectSearches(0);
    const replacement = document.createElement("h1");
    replacement.id = heading.id;
    replacement.innerHTML = heading.innerHTML;
    await act(() => {
      heading.replaceWith(replacement);
    });
    expectSearches(1);
    expect(observers.at(-1)?.observe.mock.calls.flat()).toEqual([replacement]);
    replacement.scrollIntoView = vi.fn();
    fireEvent.click(link);
    expect(replacement.scrollIntoView).toHaveBeenCalledOnce();
  });

  it("shares scans and active tracking with the panel until the last view unmounts", async () => {
    const observers = mockIntersectionObservers();
    const expectSearches = trackPageSearches();
    const notebook = mountOutline("<h1>First</h1><h2>Second</h2>", "", {
      showPanel: true,
    });
    expectSearches(1);
    expect(observers).toHaveLength(1);

    await notebook.show("<h1>First</h1><h2>Updated</h2>");
    expectSearches(1);
    expect(observers).toHaveLength(2);
    const updated = screen.getByText("Updated", { selector: "h2" });
    act(() => observers[1].emit(updated, true));
    expect(
      screen
        .getAllByRole("link", { name: "Updated" })
        .map((link) => link.classList.contains("text-accent-foreground")),
    ).toEqual([true, true]);
    expect(screen.getByRole("button", { name: "Updated" })).toHaveClass(
      "bg-foreground",
    );

    await notebook.rerender({});
    expectSearches(0);
    expect(observers[1].disconnect).not.toHaveBeenCalled();
    notebook.unmount();
    expect(observers[1].disconnect).toHaveBeenCalledOnce();
  });

  it("rebinds targets on in-place text and ID changes", async () => {
    const observers = mockIntersectionObservers();
    const expectSearches = trackPageSearches();
    mountOutline('<h2><em>Results</em></h2><h2 id="study">Study</h2>');
    expectSearches(1);
    const [textTarget, idTarget] = screen
      .getByTestId(first)
      .querySelectorAll("h2");
    const text = textTarget.querySelector("em")?.firstChild;
    expect(text).toBeInstanceOf(Text);

    await act(() => {
      text!.nodeValue = "Another title";
      idTarget.id = "another-id";
    });
    expectSearches(1);
    expect(observers[0].disconnect).toHaveBeenCalledOnce();
    expect(observers).toHaveLength(1);

    await act(() => {
      text!.nodeValue = "Results";
      idTarget.id = "study";
    });
    expectSearches(1);
    expect(observers[1].observe.mock.calls.flat()).toEqual([
      textTarget,
      idTarget,
    ]);
  });

  it("reuses heading values and targets after a timestamp-only rerun", async () => {
    const observers = mockIntersectionObservers();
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
    await act(() => observer.emitBatch([[heading, true]]));
    expect(button).toHaveClass("bg-foreground");
    expectSearches(0);

    await show(`${html}<p>New paragraph</p>`);
    expect(screen.getByText("New paragraph")).toBeInTheDocument();
    expect(store.get(cellOutlineAtom(first))).toBe(initialCell);
    expect(store.get(notebookOutline)).toBe(initialNotebook);
    expect(observers).toEqual([observer]);
    expectSearches(0);
  });

  it("updates a rich label without resolving its unchanged ID target", async () => {
    const observers = mockIntersectionObservers();
    const html = '<h1>First</h1><h2 id="study"><em>Before</em></h2>';
    const expectSearches = trackPageSearches();
    const { show } = mountOutline(html);
    expectSearches(1);
    const target = screen.getByText("Before", {
      selector: "h2 em",
    }).parentElement!;
    act(() => observers[0].emit(target, true));

    await show(html.replace("Before", "After"));

    expect(screen.getByText("After", { selector: "h2 em" }).parentElement).toBe(
      target,
    );
    expect(screen.getByRole("button", { name: "After" })).toHaveClass(
      "bg-foreground",
    );
    expect(observers).toHaveLength(1);
    expectSearches(0);
  });

  it("refreshes navigation and active tracking after an identical subtree replacement", async () => {
    vi.useFakeTimers();
    const observers = mockIntersectionObservers();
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
    act(() => oldObserver.emitBatch([[firstHeading, true]]));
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

    act(() => newObserver.emitBatch([[replacement, true]]));
    act(() => oldObserver.emitBatch([[firstHeading, true]]));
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
    const observers = mockIntersectionObservers();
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
      act(() => observer?.emitBatch(changes));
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
      const observers = mockIntersectionObservers();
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
