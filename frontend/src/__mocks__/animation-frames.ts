/* Copyright 2026 Marimo. All rights reserved. */

import { onTestFinished, vi } from "vitest";

/** Drive animation frames without changing timers used by transports. */
export function mockAnimationFrames() {
  let id = 0;
  const callbacks = new Map<number, FrameRequestCallback>();
  const request = vi
    .spyOn(globalThis, "requestAnimationFrame")
    .mockImplementation((callback) => {
      callbacks.set(++id, callback);
      return id;
    });
  const cancel = vi
    .spyOn(globalThis, "cancelAnimationFrame")
    .mockImplementation((id) => {
      callbacks.delete(id);
    });
  const visibility = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
  onTestFinished(() => {
    request.mockRestore();
    cancel.mockRestore();
    visibility.mockRestore();
  });
  return () => {
    const pending = [...callbacks.values()];
    callbacks.clear();
    pending.forEach((callback) => callback(performance.now()));
  };
}
