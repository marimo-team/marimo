/* Copyright 2026 Marimo. All rights reserved. */
// @vitest-environment jsdom

import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { createFrameBatch } from "../frame-batch";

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

it.each([false, true])(
  "coalesces ordered work and cancels an explicit flush (hidden: %s)",
  (hidden) => {
    vi.spyOn(document, "hidden", "get").mockReturnValue(hidden);
    const consume = vi.fn();
    const batch = createFrameBatch<number>({
      signal: controller.signal,
      consume,
    });
    for (let i = 0; i < 1000; i++) {
      batch.push(i);
    }
    expect(consume).not.toHaveBeenCalled();
    batch.flush();
    expect(consume.mock.calls).toEqual([
      [Array.from({ length: 1000 }, (_, i) => i)],
    ]);
    batch.flush();
    vi.runAllTimers();
    expect(consume).toHaveBeenCalledTimes(1);
  },
);

it("flushes a pending frame when the page becomes hidden", () => {
  const consume = vi.fn();
  const batch = createFrameBatch<number>({
    signal: controller.signal,
    consume,
  });
  batch.push(1);
  vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  document.dispatchEvent(new Event("visibilitychange"));
  expect(consume.mock.calls).toEqual([[[1]]]);
  batch.push(2);
  vi.advanceTimersByTime(16);
  expect(consume.mock.calls).toEqual([[[1]], [[2]]]);
});

it("puts reentrant work in a separate frame", () => {
  const consume = vi.fn((items: readonly number[]) => {
    if (items[0] === 1) {
      batch.push(2);
    }
  });
  const batch = createFrameBatch<number>({
    signal: controller.signal,
    consume,
  });
  batch.push(1);
  batch.flush();
  expect(consume.mock.calls).toEqual([[[1]]]);
  vi.advanceTimersByTime(32);
  expect(consume.mock.calls).toEqual([[[1]], [[2]]]);
});

it.each([false, true])(
  "never consumes after abort (already aborted: %s)",
  (alreadyAborted) => {
    if (alreadyAborted) {
      controller.abort();
    }
    const consume = vi.fn();
    const batch = createFrameBatch<number>({
      signal: controller.signal,
      consume,
    });
    batch.push(1);
    controller.abort();
    controller.abort();
    batch.push(2);
    batch.flush();
    document.dispatchEvent(new Event("visibilitychange"));
    vi.runAllTimers();
    expect(consume).not.toHaveBeenCalled();
  },
);

it("ignores a cancelled callback even after new work arrives", () => {
  const frames: FrameRequestCallback[] = [];
  vi.spyOn(globalThis, "requestAnimationFrame").mockImplementation((callback) =>
    frames.push(callback),
  );
  const consume = vi.fn();
  const batch = createFrameBatch<number>({
    signal: controller.signal,
    consume,
  });
  batch.push(1);
  batch.clear();
  batch.push(2);
  frames[0](0);
  expect(consume).not.toHaveBeenCalled();
  frames[1](0);
  expect(consume.mock.calls).toEqual([[[2]]]);
});

it("can schedule again after the consumer throws", () => {
  const consume = vi.fn().mockImplementationOnce(() => {
    throw new Error("failed");
  });
  const batch = createFrameBatch<number>({
    signal: controller.signal,
    consume,
  });
  batch.push(1);
  expect(() => batch.flush()).toThrow("failed");
  batch.push(2);
  vi.advanceTimersByTime(32);
  expect(consume.mock.calls).toEqual([[[1]], [[2]]]);
});

it("uses a timer when animation frames are unavailable", () => {
  vi.stubGlobal("requestAnimationFrame", undefined);
  const consume = vi.fn();
  const batch = createFrameBatch<number>({
    signal: controller.signal,
    consume,
  });
  batch.push(1);
  vi.advanceTimersByTime(16);
  expect(consume.mock.calls).toEqual([[[1]]]);
});
