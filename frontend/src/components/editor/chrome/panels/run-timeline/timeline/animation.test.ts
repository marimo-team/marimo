/* Copyright 2026 Marimo. All rights reserved. */

import { expect, it } from "vitest";
import { type RunTiming, TimelineAnimation } from "./animation";

// The second cell starts 1.5s into the run. The first has already finished.
const running: RunTiming = {
  startedAt: 0,
  latestEventAt: 1500,
  isLive: true,
  spans: new Map([
    ["first", { startedAt: 500, finishedAt: 1000 }],
    ["second", { startedAt: 1500, finishedAt: null }],
  ]),
};

const finished: RunTiming = {
  ...running,
  latestEventAt: 2200,
  isLive: false,
  spans: new Map(running.spans).set("second", {
    startedAt: 1500,
    finishedAt: 2200,
  }),
};

it("keeps the running bar on the playhead even when the browser drops frames", () => {
  const timeline = new TimelineAnimation();
  timeline.frameAt(running, { now: 1500 });

  for (const elapsedMs of [16, 141, 266, 5000]) {
    const now = 1500 + elapsedMs;
    const frame = timeline.frameAt(running, { now });
    const runningBar = frame.bars.get("second");
    expect(runningBar?.widthMs).toBe(elapsedMs);
    expect(runningBar?.elapsedMs).toBe(elapsedMs);
    expect(frame.playheadPercent).toBeCloseTo((100 * now) / frame.rangeMs);
    expect(frame.bars.get("first")?.widthMs).toBe(500);
  }
});

it("shows the host duration immediately while the bar settles to its final width", () => {
  const timeline = new TimelineAnimation();
  const live = timeline.frameAt(running, { now: 2400 });
  expect(live.bars.get("second")?.widthMs).toBe(900);

  // The completion arrives late. The host measured 700ms in this cell.
  const onCompletion = timeline.frameAt(finished, {
    now: 2416,
  });
  expect(onCompletion.bars.get("second")?.elapsedMs).toBe(700);
  expect(onCompletion.bars.get("second")?.widthMs).toBe(900);

  const settled = timeline.frameAt(finished, { now: 3000 });
  expect(settled.bars.get("second")?.widthMs).toBe(700);
  expect(settled.rangeMs).toBe(2200);
  expect(settled.needsNextFrame).toBe(false);

  const history = new TimelineAnimation();
  expect(history.frameAt(finished, { now: 3000 })).toEqual(settled);
});

it("snaps to the recorded duration when reduced motion is enabled", () => {
  const timeline = new TimelineAnimation();
  timeline.frameAt(running, { now: 2400 });

  const frame = timeline.frameAt(finished, {
    reducedMotion: true,
    now: 2416,
  });
  expect(frame.bars.get("second")?.widthMs).toBe(700);
  expect(frame.rangeMs).toBe(2200);
  expect(frame.needsNextFrame).toBe(false);
});
