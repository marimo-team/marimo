/* Copyright 2026 Marimo. All rights reserved. */

/** Coalesce invalidations without retaining events or delaying their consumers. */
export function oncePerFrame(
  publish: () => void,
  { signal }: { signal: AbortSignal },
) {
  let generation = 0;
  let cancelScheduled: (() => void) | undefined;

  function clear() {
    generation++;
    cancelScheduled?.();
    cancelScheduled = undefined;
  }

  function run() {
    const pending = cancelScheduled !== undefined;
    // Reentrant invalidations belong to the next frame.
    clear();
    if (pending && !signal.aborted) {
      publish();
    }
  }

  if (!signal.aborted) {
    signal.addEventListener("abort", clear, { once: true });
    globalThis.document?.addEventListener(
      "visibilitychange",
      () => {
        if (globalThis.document.hidden) {
          run();
        }
      },
      { signal },
    );
  }

  function schedule() {
    if (signal.aborted || cancelScheduled) {
      return;
    }
    const scheduledGeneration = generation;
    const callback = () => {
      if (scheduledGeneration === generation) {
        run();
      }
    };
    if (
      globalThis.document?.hidden ||
      typeof requestAnimationFrame === "undefined"
    ) {
      const timer = setTimeout(callback, 16);
      cancelScheduled = () => clearTimeout(timer);
    } else {
      const frame = requestAnimationFrame(callback);
      cancelScheduled = () => cancelAnimationFrame(frame);
    }
  }
  return Object.assign(schedule, { flush: run });
}
