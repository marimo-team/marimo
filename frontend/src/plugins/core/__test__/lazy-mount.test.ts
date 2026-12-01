/* Copyright 2026 Marimo. All rights reserved. */
import { afterEach, expect, it, vi } from "vitest";
import { defer, visibleForTesting } from "../lazy-mount";

afterEach(() => {
  visibleForTesting.reset();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it("mounts at once when IntersectionObserver is unavailable", () => {
  vi.stubGlobal("IntersectionObserver", undefined);
  const mount = vi.fn();
  defer(document.createElement("div"), mount);
  expect(mount).toHaveBeenCalledTimes(1);
});

it("mounts deferred elements by the deadline when the page never idles", () => {
  vi.useFakeTimers();
  vi.spyOn(performance, "now").mockImplementation(() => Date.now());
  // A busy page: idle callbacks only arrive when their timeout expires.
  vi.stubGlobal(
    "requestIdleCallback",
    (callback: IdleRequestCallback, options?: IdleRequestOptions) =>
      options?.timeout === undefined
        ? 0
        : setTimeout(
            () => callback({ didTimeout: true, timeRemaining: () => 0 }),
            options.timeout,
          ),
  );
  vi.stubGlobal(
    "IntersectionObserver",
    vi.fn(function () {
      return { observe: vi.fn(), unobserve: vi.fn(), disconnect: vi.fn() };
    }),
  );
  const mounts = Array.from({ length: 7 }, () => vi.fn());
  for (const mount of mounts) {
    defer(document.createElement("div"), mount);
  }

  vi.advanceTimersByTime(5000);
  expect(mounts.filter((mount) => mount.mock.calls.length === 1)).toHaveLength(
    6,
  );
  vi.advanceTimersByTime(1000);
  expect(mounts.every((mount) => mount.mock.calls.length === 1)).toBe(true);
});
