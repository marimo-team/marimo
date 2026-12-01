/* Copyright 2026 Marimo. All rights reserved. */

// Adapted from the marimo-team/moku Graph Explainer (Apache-2.0).
import type { ExecutionId } from "@marimo-team/client/protocol";
import { clamp } from "@/utils/math";
import { timelineTicks } from "./scale";

/** Host timestamps for one bar. A null end follows the playhead. */
export interface ExecutionSpan {
  readonly startedAtMs: number;
  readonly completedAtMs: number | null;
}

/** Host timestamps for an expanded run, in milliseconds since the Unix epoch. */
export interface RunTiming {
  readonly startedAtMs: number;
  readonly latestEventAtMs: number;
  /** Add the local frame time to estimate host time. Null keeps the ruler at the last event. */
  readonly hostTimeOriginMs: number | null;
  readonly spans: ReadonlyMap<ExecutionId, ExecutionSpan>;
}

/** A bar's offset from the run start and its width, both in milliseconds. */
export interface BarLayout {
  readonly offsetMs: number;
  readonly widthMs: number;
  /** Exact host duration once complete, even while the displayed width is settling. */
  readonly elapsedMs: number;
}

/** The bars, ruler, and optional live playhead to draw together. */
export interface TimelineFrame {
  readonly bars: ReadonlyMap<ExecutionId, BarLayout>;
  readonly rangeMs: number;
  readonly playheadPercent: number | null;
  readonly ticks: ReturnType<typeof timelineTicks>;
  /** True while the live clock advances or a visual correction is still in progress. */
  readonly needsNextFrame: boolean;
}

interface FrameOptions {
  targetTickCount?: number;
  /** A reading from `performance.now()`, in milliseconds. */
  frameTimeMs: number;
  reducedMotion?: boolean;
}

// Leave room in front of the playhead while the run is live.
const PLAYHEAD_MARGIN_MS = 48;

function axisTarget(run: RunTiming, frameTimeMs: number) {
  return run.hostTimeOriginMs === null
    ? run.latestEventAtMs
    : Math.max(run.hostTimeOriginMs + frameTimeMs, run.latestEventAtMs) +
        PLAYHEAD_MARGIN_MS;
}

/** Keep one animation per expanded run so its ruler and bars move together. */
export class TimelineAnimation {
  private readonly axisEnd = new AnimatedTime();
  private barAnimations = new Map<ExecutionId, AnimatedTime>();
  private previousRun?: RunTiming;

  /** Compute the next frame. Pass a new timing snapshot when host records change. */
  public frameAt(run: RunTiming, options: FrameOptions): TimelineFrame {
    const previous = this.previousRun ?? run;
    this.previousRun = run;
    const target = axisTarget(run, options.frameTimeMs);
    // Compare at the same instant so a delayed frame advances smoothly.
    const axisEnd = this.axisEnd.update(
      target,
      target !== axisTarget(previous, options.frameTimeMs),
      options,
    );
    const rangeMs = Math.max(1, axisEnd - run.startedAtMs);
    const playheadAt = Math.max(run.startedAtMs, axisEnd - PLAYHEAD_MARGIN_MS);

    const bars = new Map<ExecutionId, BarLayout>();
    const nextAnimations = new Map<ExecutionId, AnimatedTime>();
    let needsNextFrame =
      run.hostTimeOriginMs !== null || this.axisEnd.isSettling;

    for (const [id, span] of run.spans) {
      const animation = this.barAnimations.get(id) ?? new AnimatedTime();
      const end = span.completedAtMs ?? playheadAt;
      const displayedEnd = animation.update(
        end,
        span.completedAtMs !== previous.spans.get(id)?.completedAtMs,
        options,
      );
      bars.set(id, {
        offsetMs: span.startedAtMs - run.startedAtMs,
        widthMs: Math.max(0, displayedEnd - span.startedAtMs),
        elapsedMs: Math.max(0, end - span.startedAtMs),
      });
      nextAnimations.set(id, animation);
      needsNextFrame ||= animation.isSettling;
    }
    this.barAnimations = nextAnimations;

    return {
      bars,
      rangeMs,
      playheadPercent:
        run.hostTimeOriginMs !== null
          ? ((playheadAt - run.startedAtMs) / rangeMs) * 100
          : null,
      ticks: timelineTicks(rangeMs, options.targetTickCount ?? 6),
      needsNextFrame,
    };
  }
}

const SETTLE_MS = 160;

/** A corrected timestamp starts where it was last drawn and eases to the host's time. */
class AnimatedTime {
  private displayed?: number;
  private offsetMs = 0;
  private settlesAt = 0;

  public update(
    target: number,
    corrected: boolean,
    { frameTimeMs, reducedMotion }: FrameOptions,
  ) {
    if (corrected && this.displayed !== undefined) {
      this.offsetMs = this.displayed - target;
      this.settlesAt = frameTimeMs + SETTLE_MS;
    }
    if (reducedMotion || frameTimeMs >= this.settlesAt) {
      this.offsetMs = 0;
    }

    const fractionLeft = clamp(
      (this.settlesAt - frameTimeMs) / SETTLE_MS,
      0,
      1,
    );
    this.displayed = target + this.offsetMs * fractionLeft ** 3;
    return this.displayed;
  }

  public get isSettling() {
    return this.offsetMs !== 0;
  }
}
