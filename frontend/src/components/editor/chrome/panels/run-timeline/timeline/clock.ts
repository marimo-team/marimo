/* Copyright 2026 Marimo. All rights reserved. */

import { atom, useAtomValue } from "jotai";
import { activeNotebookFrameAtom } from "@/core/session/active-notebook";

const hostNowAtom = atom((get) => {
  const frame = get(activeNotebookFrameAtom);
  const origin = frame && get(frame.hostTimeOriginAtom);
  // In-process backends can omit both attachment and publication times.
  const timeOrigin = origin ?? performance.timeOrigin;
  return () => timeOrigin + performance.now();
});

export function useHostNow() {
  return useAtomValue(hostNowAtom);
}

export function timestampMs(timestamp: string): number;
export function timestampMs(
  timestamp: string | null | undefined,
): number | null;
export function timestampMs(
  timestamp: string | null | undefined,
): number | null {
  if (timestamp == null) {
    return null;
  }
  // Date.parse drops the host's sub-millisecond precision.
  const fraction = /\.\d{3}(\d+)/.exec(timestamp);
  return Date.parse(timestamp) + (fraction ? Number(`0.${fraction[1]}`) : 0);
}
