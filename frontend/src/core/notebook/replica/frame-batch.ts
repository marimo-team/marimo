/* Copyright 2026 Marimo. All rights reserved. */

/** Ordered frame batches owned by a connection's lifetime. */
export function createFrameBatch<T>({
  signal,
  consume,
}: {
  signal: AbortSignal;
  consume: (items: readonly T[]) => void;
}) {
  let pending: T[] = [];
  let generation = 0;
  let cancelScheduled: (() => void) | undefined;

  function clear() {
    generation++;
    cancelScheduled?.();
    cancelScheduled = undefined;
    pending = [];
  }

  function flush() {
    const batch = pending;
    // Detach before consuming: reentrant enqueueing belongs to the next batch.
    clear();
    if (!signal.aborted && batch.length > 0) {
      consume(batch);
    }
  }

  if (!signal.aborted) {
    signal.addEventListener("abort", clear, { once: true });
    globalThis.document?.addEventListener(
      "visibilitychange",
      () => {
        if (globalThis.document.hidden) {
          flush();
        }
      },
      { signal },
    );
  }

  return {
    flush,
    clear,
    push(item: T) {
      if (signal.aborted) {
        return;
      }
      pending.push(item);
      if (cancelScheduled) {
        return;
      }
      const scheduledGeneration = generation;
      const run = () => {
        if (scheduledGeneration === generation) {
          flush();
        }
      };
      if (
        globalThis.document?.hidden ||
        typeof requestAnimationFrame === "undefined"
      ) {
        const timer = setTimeout(run, 16);
        cancelScheduled = () => clearTimeout(timer);
      } else {
        const frame = requestAnimationFrame(run);
        cancelScheduled = () => cancelAnimationFrame(frame);
      }
    },
  };
}
