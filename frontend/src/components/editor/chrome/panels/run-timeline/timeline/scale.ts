/* Copyright 2026 Marimo. All rights reserved. */

import { clamp } from "@/utils/math";

const DAY_MS = 86_400_000;

// Each coarser interval is a multiple of the previous one, so its ticks keep their identity.
const INTERVALS = [
  1,
  5,
  25,
  50,
  100,
  200,
  1000,
  2000,
  10_000,
  30_000,
  60_000,
  120_000,
  600_000,
  1_800_000,
  3_600_000,
  21_600_000,
  DAY_MS,
];

export function timelineTicks(rangeMs: number, maxTicks: number) {
  const spacing = rangeMs / maxTicks;
  const index = INTERVALS.findIndex((interval) => interval >= spacing * 0.75);
  let minorInterval: number;
  let majorInterval: number;

  if (index === -1) {
    // Beyond one day, keep doubling the interval as the chart grows.
    minorInterval = DAY_MS * 2 ** Math.ceil(Math.log2(spacing / DAY_MS));
    majorInterval = minorInterval * 2;
  } else {
    minorInterval = INTERVALS[index];
    majorInterval = INTERVALS[index + 1] ?? minorInterval * 2;
  }

  // Minor ticks fade as their labels get closer. Major ticks stay in place.
  const minorOpacity = clamp((minorInterval / spacing - 0.75) * 4, 0, 1);
  const ticks = [];
  const lastTick = Math.floor(rangeMs / minorInterval);
  for (let i = 0; i <= lastTick; i++) {
    const value = i * minorInterval;
    const opacity = value % majorInterval === 0 ? 1 : minorOpacity;
    const edgeOpacity = Math.min(1, (rangeMs - value) / (spacing / 2));
    ticks.push({ value, opacity: Math.min(opacity, edgeOpacity) });
  }
  return ticks;
}

export function timelineLabel(milliseconds: number) {
  if (milliseconds === 0) {
    return "0s";
  }
  if (milliseconds < 1000) {
    return `${Math.round(milliseconds)}ms`;
  }
  const seconds = Math.round(milliseconds / 1000);
  if (seconds < 60) {
    return `${milliseconds / 1000}s`;
  }

  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) {
    const remainder = seconds % 60;
    return remainder === 0 ? `${minutes}m` : `${minutes}m ${remainder}s`;
  }

  const hours = Math.floor(minutes / 60);
  const remainder = minutes % 60;
  return remainder === 0 ? `${hours}h` : `${hours}h ${remainder}m`;
}
