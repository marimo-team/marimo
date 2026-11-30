/* Copyright 2026 Marimo. All rights reserved. */
import type { ProfilerOnRenderCallback } from "react";

/** Counts committed subtree renders, not render attempts or elapsed time. */
export function createRenderTracker() {
  const counts = new Map<string, number>();
  const onRender: ProfilerOnRenderCallback = (id) => {
    counts.set(id, (counts.get(id) ?? 0) + 1);
  };
  return {
    onRender,
    reset: () => counts.clear(),
    counts: (): Record<string, number> => Object.fromEntries(counts),
  };
}
