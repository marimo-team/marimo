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
    element.getClientRects = () => [{ top }] as unknown as DOMRectList;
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

    // A scroll with no input event, as from find in page, moves a container
    // and the heading with it.
    Object.defineProperty(container, "scrollTop", { value: 500 });
    setTop(heading, -500);
    container.dispatchEvent(new Event("scroll"));
    container.prepend(document.createElement("table"));
    await settle();
    expect(scrollIntoView).toHaveBeenCalledOnce();
  });

  it("keeps the heading in place through the browser's scroll anchoring", async () => {
    renderHook(() => useScrollToUrlFragment());
    const heading = addHeading("later-section");
    await settle();

    // Scroll anchoring scrolls a container to hold the heading where it is
    // while an output renders above it.
    Object.defineProperty(container, "scrollTop", { value: 250 });
    container.prepend(document.createElement("table"));
    container.dispatchEvent(new Event("scroll"));
    await settle();
    expect(scrollIntoView).toHaveBeenCalledOnce();

    // A later reflow that anchoring does not correct moves the heading.
    setTop(heading, 301);
    container.prepend(document.createElement("table"));
    await settle();
    expect(scrollIntoView).toHaveBeenCalledTimes(2);
  });

  it("keeps the heading in place when a reflow lands before anchoring's scroll event", async () => {
    renderHook(() => useScrollToUrlFragment());
    const heading = addHeading("later-section");
    await settle();

    // Outputs arriving together: one is held by anchoring, which scrolls the
    // container by 250 px, and one moves the heading 301 px before the
    // scroll event fires.
    Object.defineProperty(container, "scrollTop", { value: 250 });
    setTop(heading, 301);
    container.prepend(document.createElement("table"));
    container.dispatchEvent(new Event("scroll"));
    await settle();
    expect(scrollIntoView).toHaveBeenCalledTimes(2);
  });

  it("stops once the reader scrolls back after the browser's scroll anchoring", async () => {
    renderHook(() => useScrollToUrlFragment());
    const heading = addHeading("later-section");
    await settle();

    Object.defineProperty(container, "scrollTop", {
      value: 250,
      configurable: true,
    });
    container.prepend(document.createElement("table"));
    container.dispatchEvent(new Event("scroll"));
    await settle();

    // Find in page scrolls back up, and the heading moves down with the
    // content.
    Object.defineProperty(container, "scrollTop", { value: 0 });
    setTop(heading, 250);
    container.dispatchEvent(new Event("scroll"));
    container.prepend(document.createElement("table"));
    await settle();
    expect(scrollIntoView).toHaveBeenCalledOnce();
  });

  it("stops once the reader scrolls while the heading is hidden", async () => {
    renderHook(() => useScrollToUrlFragment());
    const heading = addHeading("later-section");
    await settle();

    // A hidden element has no boxes, and its top stays 0 however the page
    // scrolls.
    heading.getClientRects = () => [] as unknown as DOMRectList;
    Object.defineProperty(container, "scrollTop", { value: 500 });
    container.dispatchEvent(new Event("scroll"));
    setTop(heading, 300);
    container.prepend(document.createElement("table"));
    await settle();
    expect(scrollIntoView).toHaveBeenCalledOnce();
  });

  it("ignores the scroll event of its own scroll", async () => {
    renderHook(() => useScrollToUrlFragment());
    const heading = addHeading("later-section");
    await settle();

    container.dispatchEvent(new Event("scroll"));
    setTop(heading, 285);
    container.prepend(document.createElement("table"));
    await settle();
    expect(scrollIntoView).toHaveBeenCalledTimes(2);
  });

  it("stops once a scroll moves nested containers together", async () => {
    const outer = document.createElement("div");
    document.body.append(outer);
    outer.append(container);
    renderHook(() => useScrollToUrlFragment());
    const heading = addHeading("later-section");
    await settle();

    // A script scrolls another element into view: the inner container
    // scrolls down 165 px and the outer one up 100 px, so the heading moves
    // up 65 px.
    Object.defineProperty(container, "scrollTop", { value: 165 });
    Object.defineProperty(outer, "scrollTop", { value: -100 });
    setTop(heading, -65);
    container.dispatchEvent(new Event("scroll"));
    outer.dispatchEvent(new Event("scroll"));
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
