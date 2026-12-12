/* Copyright 2026 Marimo. All rights reserved. */

import { useEffect } from "react";

const READER_EVENTS = ["wheel", "touchmove", "keydown", "pointerdown"];

export function fragmentTargetId(hash: string): string | null {
  const fragment = hash.startsWith("#") ? hash.slice(1) : hash;
  // Cell links, slides, mo.routes, and WASM handle their own fragments.
  if (
    !fragment ||
    fragment.startsWith("/") ||
    fragment.startsWith("scrollTo=") ||
    fragment.startsWith("code/")
  ) {
    return null;
  }
  try {
    return decodeURIComponent(fragment);
  } catch {
    return fragment;
  }
}

/** Keep the URL fragment target in view as notebook outputs render. */
export function useScrollToUrlFragment() {
  useEffect(() => {
    const id = fragmentTargetId(window.location.hash);
    if (!id) {
      return;
    }

    let pinnedTop: number | null = null;
    const scrollPositions = new Map<Element, number>();
    let frame: number | null = null;

    const topOf = (element: Element) => element.getBoundingClientRect().top;

    const updateScrollPositions = () => {
      let scrollDelta = 0;
      for (const [ancestor, previousTop] of scrollPositions) {
        const currentTop = ancestor.scrollTop;
        scrollDelta += currentTop - previousTop;
        scrollPositions.set(ancestor, currentTop);
      }
      return scrollDelta;
    };

    const pin = (target: HTMLElement) => {
      target.scrollIntoView({ block: "start" });
      pinnedTop = topOf(target);
      updateScrollPositions();
    };

    const check = () => {
      frame = null;
      const target = document.getElementById(id);
      if (!target) {
        return;
      }
      if (pinnedTop === null) {
        pin(target);
        for (
          let ancestor = target.parentElement;
          ancestor;
          ancestor = ancestor.parentElement
        ) {
          scrollPositions.set(ancestor, ancestor.scrollTop);
          resizeObserver.observe(ancestor);
        }
      } else if (Math.abs(topOf(target) - pinnedTop) > 1) {
        pin(target);
      }
    };

    const scheduleCheck = () => {
      frame ??= requestAnimationFrame(check);
    };

    const stop = () => {
      observer.disconnect();
      resizeObserver.disconnect();
      if (frame !== null) {
        cancelAnimationFrame(frame);
      }
      for (const event of READER_EVENTS) {
        window.removeEventListener(event, stop, { capture: true });
      }
      window.removeEventListener("scroll", onScroll, { capture: true });
    };

    const onScroll = (event: Event) => {
      const scrolled =
        event.target === document ? document.scrollingElement : event.target;
      if (!(scrolled instanceof Element) || pinnedTop === null) {
        return;
      }
      const position = scrollPositions.get(scrolled);
      if (
        position === undefined ||
        Math.abs(scrolled.scrollTop - position) <= 1
      ) {
        return;
      }
      const target = document.getElementById(id);
      if (!target) {
        return;
      }

      const scrollDelta = updateScrollPositions();
      const targetDelta = topOf(target) - pinnedTop;
      // Browser scroll anchoring also fires a scroll event, but it offsets a
      // layout shift. A standalone scroll moves the heading with its containers.
      if (
        target.getClientRects().length === 0 ||
        Math.abs(targetDelta + scrollDelta) <= 1
      ) {
        stop();
      }
    };

    const observer = new MutationObserver(scheduleCheck);
    const resizeObserver = new ResizeObserver(scheduleCheck);
    observer.observe(document.body, { childList: true, subtree: true });
    for (const event of READER_EVENTS) {
      window.addEventListener(event, stop, { capture: true, passive: true });
    }
    window.addEventListener("scroll", onScroll, {
      capture: true,
      passive: true,
    });
    check();
    return stop;
  }, []);
}
