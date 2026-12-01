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

  function addHeading(id: string): HTMLElement {
    const heading = document.createElement("h2");
    heading.id = id;
    document.body.append(heading);
    return heading;
  }

  // MutationObserver callbacks run as microtasks.
  const flushMutations = () => new Promise((resolve) => setTimeout(resolve));

  beforeEach(() => {
    scrollIntoView = vi.fn<Element["scrollIntoView"]>();
    Element.prototype.scrollIntoView = scrollIntoView;
    window.history.replaceState(null, "", "/?file=notebook.py#later-section");
  });

  afterEach(() => {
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
    await flushMutations();
    expect(scrollIntoView).not.toHaveBeenCalled();

    const heading = addHeading("later-section");
    await flushMutations();
    expect(scrollIntoView).toHaveBeenCalledOnce();
    expect(scrollIntoView.mock.contexts[0]).toBe(heading);
  });

  it("scrolls only once", async () => {
    renderHook(() => useScrollToUrlFragment());
    const heading = addHeading("later-section");
    await flushMutations();
    heading.remove();
    document.body.append(heading);
    await flushMutations();
    expect(scrollIntoView).toHaveBeenCalledOnce();
  });

  it("leaves the page alone once the reader scrolls", async () => {
    renderHook(() => useScrollToUrlFragment());
    window.dispatchEvent(new WheelEvent("wheel"));
    addHeading("later-section");
    await flushMutations();
    expect(scrollIntoView).not.toHaveBeenCalled();
  });

  it("stops waiting when unmounted", async () => {
    const { unmount } = renderHook(() => useScrollToUrlFragment());
    unmount();
    addHeading("later-section");
    await flushMutations();
    expect(scrollIntoView).not.toHaveBeenCalled();
  });

  it("ignores a #scrollTo= cell link", async () => {
    window.history.replaceState(null, "", "/#scrollTo=later-section");
    renderHook(() => useScrollToUrlFragment());
    addHeading("later-section");
    await flushMutations();
    expect(scrollIntoView).not.toHaveBeenCalled();
  });
});
