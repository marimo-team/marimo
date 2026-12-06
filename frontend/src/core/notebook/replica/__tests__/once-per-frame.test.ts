/* Copyright 2026 Marimo. All rights reserved. */
// @vitest-environment jsdom

import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { oncePerFrame } from "../once-per-frame";

let controller: AbortController;
beforeEach(() => {
  controller = new AbortController();
  vi.useFakeTimers();
  vi.spyOn(document, "hidden", "get").mockReturnValue(false);
});
afterEach(() => {
  controller.abort();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

it.each([false, true])("coalesces invalidations (hidden: %s)", (hidden) => {
  vi.spyOn(document, "hidden", "get").mockReturnValue(hidden);
  const publish = vi.fn();
  const schedule = oncePerFrame(publish, { signal: controller.signal });
  for (let i = 0; i < 1000; i++) {
    schedule();
  }
  expect(publish).not.toHaveBeenCalled();
  vi.advanceTimersByTime(32);
  expect(publish).toHaveBeenCalledOnce();
});

it("publishes pending work when the page becomes hidden and ignores the cancelled frame", () => {
  const frames: FrameRequestCallback[] = [];
  vi.spyOn(globalThis, "requestAnimationFrame").mockImplementation((callback) =>
    frames.push(callback),
  );
  const publish = vi.fn();
  const schedule = oncePerFrame(publish, { signal: controller.signal });
  schedule();
  vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  document.dispatchEvent(new Event("visibilitychange"));
  expect(publish).toHaveBeenCalledOnce();
  schedule();
  frames[0](0);
  expect(publish).toHaveBeenCalledOnce();
  vi.advanceTimersByTime(16);
  expect(publish).toHaveBeenCalledTimes(2);
});

it("puts reentrant work in the next frame", () => {
  const publish = vi.fn().mockImplementationOnce(() => schedule());
  const schedule = oncePerFrame(publish, { signal: controller.signal });
  schedule();
  vi.advanceTimersToNextFrame();
  expect(publish).toHaveBeenCalledOnce();
  vi.advanceTimersToNextFrame();
  expect(publish).toHaveBeenCalledTimes(2);
});

it.each([false, true])(
  "never publishes after abort (already aborted: %s)",
  (alreadyAborted) => {
    if (alreadyAborted) {
      controller.abort();
    }
    const publish = vi.fn();
    const schedule = oncePerFrame(publish, { signal: controller.signal });
    schedule();
    controller.abort();
    schedule();
    document.dispatchEvent(new Event("visibilitychange"));
    vi.runAllTimers();
    expect(publish).not.toHaveBeenCalled();
  },
);

it("can schedule again after publication throws", () => {
  const publish = vi.fn().mockImplementationOnce(() => {
    throw new Error("failed");
  });
  const schedule = oncePerFrame(publish, { signal: controller.signal });
  schedule();
  expect(() => vi.advanceTimersToNextFrame()).toThrow("failed");
  schedule();
  vi.advanceTimersToNextFrame();
  expect(publish).toHaveBeenCalledTimes(2);
});

it("uses a timer without animation frames", () => {
  vi.stubGlobal("requestAnimationFrame", undefined);
  const publish = vi.fn();
  oncePerFrame(publish, { signal: controller.signal })();
  vi.advanceTimersByTime(16);
  expect(publish).toHaveBeenCalledOnce();
});
