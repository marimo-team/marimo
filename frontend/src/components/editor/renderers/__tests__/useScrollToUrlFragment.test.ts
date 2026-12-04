/* Copyright 2026 Marimo. All rights reserved. */

import { renderHook } from "@testing-library/react";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  type Mock,
  vi,
} from "vitest";
import {
  fragmentTargetId,
  useScrollToUrlFragment,
} from "../useScrollToUrlFragment";

describe("fragmentTargetId", () => {
  it.each([
    ["#later-section", "later-section"],
    ["#caf%C3%A9", "café"],
    ["#100%", "100%"],
    ["", null],
    ["#", null],
    ["#scrollTo=my_cell", null],
    ["#/slide/2", null],
    ["#code/print(1)", null],
  ])("%s -> %s", (hash, expected) => {
    expect(fragmentTargetId(hash)).toBe(expected);
  });
});

describe("useScrollToUrlFragment", () => {
  const originalHref = window.location.href;
  let scrollIntoView: Mock<Element["scrollIntoView"]>;
  let container: HTMLElement;

  // jsdom has no layout, so each heading reports the top it is given.
  function addHeading(id: string, top = 0): HTMLElement {
    const heading = document.createElement("h2");
    heading.id = id;
    setTop(heading, top);
    container.append(heading);
    return heading;
  }

  function setTop(element: HTMLElement, top: number) {
    element.getBoundingClientRect = () => ({ top }) as DOMRect;
  }

  // Lets MutationObserver callbacks and animation frames run.
  const settle = () => new Promise((resolve) => setTimeout(resolve));

  beforeEach(() => {
    scrollIntoView = vi.fn<Element["scrollIntoView"]>();
    Element.prototype.scrollIntoView = scrollIntoView;
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((cb) => {
      queueMicrotask(() => cb(0));
      return 1;
    });
    vi.spyOn(window, "cancelAnimationFrame").mockReturnValue(undefined);
    container = document.createElement("div");
    document.body.append(container);
    window.history.replaceState(null, "", "/?file=notebook.py#later-section");
  });

  afterEach(() => {
    vi.restoreAllMocks();
    window.history.replaceState(null, "", originalHref);
    document.body.innerHTML = "";
  });

  it("scrolls to a heading that is already rendered", () => {
    const heading = addHeading("later-section");
    renderHook(() => useScrollToUrlFragment());
    expect(scrollIntoView).toHaveBeenCalledOnce();
    expect(scrollIntoView.mock.contexts[0]).toBe(heading);
  });

  it("scrolls to a heading once it renders", async () => {
    renderHook(() => useScrollToUrlFragment());
    expect(scrollIntoView).not.toHaveBeenCalled();

    addHeading("other-section");
    await settle();
    expect(scrollIntoView).not.toHaveBeenCalled();

    const heading = addHeading("later-section");
    await settle();
    expect(scrollIntoView).toHaveBeenCalledOnce();
    expect(scrollIntoView.mock.contexts[0]).toBe(heading);
  });

  it("does not scroll again while the heading stays in place", async () => {
    renderHook(() => useScrollToUrlFragment());
    addHeading("later-section");
    await settle();
    container.append(document.createElement("p"));
    await settle();
    expect(scrollIntoView).toHaveBeenCalledOnce();
  });

  it("keeps the heading in place while outputs above it render", async () => {
    renderHook(() => useScrollToUrlFragment());
    const heading = addHeading("later-section");
    await settle();

    setTop(heading, 285);
    container.prepend(document.createElement("table"));
    await settle();
    expect(scrollIntoView).toHaveBeenCalledTimes(2);
  });

  it("leaves the page alone once the reader scrolls", async () => {
    renderHook(() => useScrollToUrlFragment());
    window.dispatchEvent(new WheelEvent("wheel"));
    addHeading("later-section");
    await settle();
    expect(scrollIntoView).not.toHaveBeenCalled();
  });

  it("stops keeping the heading in place once the reader scrolls it away", async () => {
    renderHook(() => useScrollToUrlFragment());
    const heading = addHeading("later-section");
    await settle();

    // A scroll through the scrollbar moves a container by itself.
    Object.defineProperty(container, "scrollTop", { value: 500 });
    container.dispatchEvent(new Event("scroll"));
    setTop(heading, -500);
    container.prepend(document.createElement("table"));
    await settle();
    expect(scrollIntoView).toHaveBeenCalledOnce();
  });

  it("stops waiting when unmounted", async () => {
    const { unmount } = renderHook(() => useScrollToUrlFragment());
    unmount();
    addHeading("later-section");
    await settle();
    expect(scrollIntoView).not.toHaveBeenCalled();
  });

  it("ignores a #scrollTo= cell link", async () => {
    window.history.replaceState(null, "", "/#scrollTo=later-section");
    renderHook(() => useScrollToUrlFragment());
    addHeading("later-section");
    await settle();
    expect(scrollIntoView).not.toHaveBeenCalled();
  });
});
