/* Copyright 2026 Marimo. All rights reserved. */

import { expect, it } from "vitest";
import { type RunTiming, TimelineAnimation } from "./animation";

const origin = Date.UTC(2026, 9, 1);

// The second cell starts 1.5s into the run. The first has already finished.
const running: RunTiming = {
  startedAtMs: origin,
  latestEventAtMs: origin + 1500,
  hostTimeOriginMs: origin,
  spans: new Map([
    ["first", { startedAtMs: origin + 500, completedAtMs: origin + 1000 }],
    ["second", { startedAtMs: origin + 1500, completedAtMs: null }],
  ]),
};

const finished: RunTiming = {
  ...running,
  latestEventAtMs: origin + 2200,
  hostTimeOriginMs: null,
  spans: new Map(running.spans).set("second", {
    startedAtMs: origin + 1500,
    completedAtMs: origin + 2200,
  }),
};

it("keeps the running bar on the playhead even when the browser drops frames", () => {
  const timeline = new TimelineAnimation();
  timeline.frameAt(running, { frameTimeMs: 1500 });

  for (const elapsedMs of [16.1, 32.2, 266, 5000]) {
    const frameTimeMs = 1500 + elapsedMs;
    const frame = timeline.frameAt(running, { frameTimeMs });
    const runningBar = frame.bars.get("second");
    expect(runningBar?.widthMs).toBeCloseTo(elapsedMs);
    expect(runningBar?.elapsedMs).toBeCloseTo(elapsedMs);
    expect(frame.playheadPercent).toBeCloseTo(
      (100 * frameTimeMs) / frame.rangeMs,
    );
    expect(frame.bars.get("first")?.widthMs).toBe(500);
  }
});

it("shows the host duration immediately while the bar settles to its final width", () => {
  const timeline = new TimelineAnimation();
  const live = timeline.frameAt(running, { frameTimeMs: 2400 });
  expect(live.bars.get("second")?.widthMs).toBe(900);

  // The completion arrives late. The host measured 700ms in this cell.
  const onCompletion = timeline.frameAt(finished, {
    frameTimeMs: 2416,
  });
  expect(onCompletion.bars.get("second")?.elapsedMs).toBe(700);
  expect(onCompletion.bars.get("second")?.widthMs).toBe(900);

  const settled = timeline.frameAt(finished, { frameTimeMs: 3000 });
  expect(settled.bars.get("second")?.widthMs).toBe(700);
  expect(settled.rangeMs).toBe(2200);
  expect(settled.needsNextFrame).toBe(false);

  const history = new TimelineAnimation();
  expect(history.frameAt(finished, { frameTimeMs: 3000 })).toEqual(settled);
});

it("snaps to the recorded duration when reduced motion is enabled", () => {
  const timeline = new TimelineAnimation();
  timeline.frameAt(running, { frameTimeMs: 2400 });

  const frame = timeline.frameAt(finished, {
    reducedMotion: true,
    frameTimeMs: 2416,
  });
  expect(frame.bars.get("second")?.widthMs).toBe(700);
  expect(frame.rangeMs).toBe(2200);
  expect(frame.needsNextFrame).toBe(false);
});
