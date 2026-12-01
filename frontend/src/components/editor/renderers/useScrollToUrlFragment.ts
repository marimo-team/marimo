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
 * (`?file=notebook.py#my-heading`), once it renders.
 *
 * Cell outputs render after the page loads, so the browser's own scroll to
 * the fragment finds nothing. This waits for the element and scrolls to it
 * once, unless the reader scrolls, taps or types first.
 */
export function useScrollToUrlFragment() {
  useEffect(() => {
    const id = fragmentTargetId(window.location.hash);
    if (!id) {
      return;
    }

    const stop = () => {
      observer.disconnect();
      for (const event of READER_EVENTS) {
        window.removeEventListener(event, stop, { capture: true });
      }
    };
    const scrollWhenRendered = () => {
      const target = document.getElementById(id);
      if (target) {
        stop();
        target.scrollIntoView({ block: "start" });
      }
    };

    const observer = new MutationObserver(scrollWhenRendered);
    observer.observe(document.body, { childList: true, subtree: true });
    for (const event of READER_EVENTS) {
      window.addEventListener(event, stop, { capture: true, passive: true });
    }
    scrollWhenRendered();
    return stop;
  }, []);
}
