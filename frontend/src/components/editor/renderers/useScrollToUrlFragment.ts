/* Copyright 2026 Marimo. All rights reserved. */

import { useEffect } from "react";

/** Input that means the reader has started to move through the page. */
const READER_EVENTS = ["wheel", "touchmove", "keydown", "pointerdown"];

/**
 * The element id a URL fragment names, or null when the fragment is not an
 * element id: `#scrollTo=<cell name>` (handled by useFocusFirstEditor), and
 * the `#/...` and `#code/...` routes of the slides layout, mo.routes and WASM.
 */
export function fragmentTargetId(hash: string): string | null {
  const fragment = hash.startsWith("#") ? hash.slice(1) : hash;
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

/**
 * Scroll to the element the URL fragment names, such as a markdown heading
 * (`?file=notebook.py#my-heading`), once it renders, and keep it there while
 * the rest of the notebook renders.
 *
 * Cell outputs render after the page loads, so the browser's own scroll to
 * the fragment finds nothing. Outputs above the element can also render after
 * it, as when a page reconnects to a running session, and the browser's
 * scroll anchoring does not hold the element in place then. So this scrolls
 * to the element when it appears and again whenever it moves, until the
 * reader scrolls, taps or types.
 */
export function useScrollToUrlFragment() {
  useEffect(() => {
    const id = fragmentTargetId(window.location.hash);
    if (!id) {
      return;
    }

    // Where the element sits after the last scroll to it; null until then.
    let pinnedTop: number | null = null;
    // The element's ancestors, and how far each was scrolled by that scroll.
    const ancestors: Element[] = [];
    const scrollPositions = new Map<Element, number>();
    let frame: number | null = null;

    const topOf = (element: Element) => element.getBoundingClientRect().top;

    const pin = (target: HTMLElement) => {
      target.scrollIntoView({ block: "start" });
      pinnedTop = topOf(target);
      for (const ancestor of ancestors) {
        scrollPositions.set(ancestor, ancestor.scrollTop);
      }
    };

    const check = () => {
      frame = null;
      const target = document.getElementById(id);
      if (!target) {
        return;
      }
      if (pinnedTop === null) {
        for (
          let ancestor = target.parentElement;
          ancestor;
          ancestor = ancestor.parentElement
        ) {
          ancestors.push(ancestor);
          resizeObserver.observe(ancestor);
        }
        pin(target);
      } else if (Math.abs(topOf(target) - pinnedTop) > 1) {
        pin(target);
      }
    };

    // Layout is read once a frame, however many changes arrive in it.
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

    // Input from the reader stops tracking before it scrolls anything, so a
    // scroll that arrives here came without input: from the browser, or from
    // find in page or a script. One of the latter moves the element with its
    // containers, by as much as they scrolled together. Scroll anchoring
    // instead moves a container to hold the element in place as content
    // renders above it, and content that rendered in the same frame may have
    // moved the element as well. A hidden element does not move, so any
    // scroll counts as the reader's.
    const onScroll = (event: Event) => {
      const scrolled =
        event.target === document ? document.scrollingElement : event.target;
      const target = document.getElementById(id);
      if (!(scrolled instanceof Element) || !target || pinnedTop === null) {
        return;
      }
      const position = scrollPositions.get(scrolled);
      // Also the scroll event of this hook's own scrollIntoView.
      if (
        position === undefined ||
        Math.abs(scrolled.scrollTop - position) <= 1
      ) {
        return;
      }
      let scrolledBy = 0;
      for (const [ancestor, saved] of scrollPositions) {
        scrolledBy += ancestor.scrollTop - saved;
      }
      if (
        target.getClientRects().length === 0 ||
        Math.abs(topOf(target) - pinnedTop + scrolledBy) <= 1
      ) {
        stop();
        return;
      }
      for (const ancestor of ancestors) {
        scrollPositions.set(ancestor, ancestor.scrollTop);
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
