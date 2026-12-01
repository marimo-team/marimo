/* Copyright 2026 Marimo. All rights reserved. */

// Adapted from the marimo-team/moku Graph Explainer (Apache-2.0).
import type { ExecutionId } from "@marimo-team/client/protocol";
import { clamp } from "@/utils/math";
import { shallowCompare } from "@/utils/shallow-compare";
import { timelineTicks } from "./scale";

export interface ExecutionSpan {
  startedAt: number;
  finishedAt: number | null;
}

export interface RunTiming {
  startedAt: number;
  latestEventAt: number;
  isLive: boolean;
  spans: ReadonlyMap<ExecutionId, ExecutionSpan>;
}

export interface BarLayout {
  offsetMs: number;
  widthMs: number;
  elapsedMs: number;
  isRunning: boolean;
}

export interface TimelineFrame {
  bars: ReadonlyMap<ExecutionId, BarLayout>;
  rangeMs: number;
  playheadPercent: number | null;
  ticks: ReturnType<typeof timelineTicks>;
  needsNextFrame: boolean;
}

interface FrameOptions {
  maxTicks?: number;
  now: number;
  reducedMotion?: boolean;
}

// Leave room in front of the playhead while the run is live.
const PLAYHEAD_MARGIN_MS = 48;

/** One animation per expanded run. The ruler and the bars share its clock. */
export class TimelineAnimation {
  private readonly axisEnd = new AnimatedTime();
  private previousAxis?: { drawnAt: number; targetEnd: number };
  private executions = new Map<ExecutionId, BarAnimation>();

  public frameAt(run: RunTiming, options: FrameOptions): TimelineFrame {
    const axisEnd = this.updateAxis(run, options);
    const rangeMs = Math.max(1, axisEnd - run.startedAt);
    const playheadAt = run.isLive
      ? Math.max(run.startedAt, axisEnd - PLAYHEAD_MARGIN_MS)
      : run.latestEventAt;
    const playheadMs = playheadAt - run.startedAt;

    const bars = new Map<ExecutionId, BarLayout>();
    const nextAnimations = new Map<ExecutionId, BarAnimation>();
    const viewport = { runStart: run.startedAt, playheadAt };
    let needsNextFrame = run.isLive || this.axisEnd.isSettling;

    for (const [id, span] of run.spans) {
      const animation = this.executions.get(id) ?? new BarAnimation();
      bars.set(id, animation.draw(span, viewport, options));
      nextAnimations.set(id, animation);
      needsNextFrame ||= animation.isSettling;
    }
    this.executions = nextAnimations;

    return {
      bars,
      rangeMs,
      playheadPercent: run.isLive ? (playheadMs / rangeMs) * 100 : null,
      ticks: timelineTicks(rangeMs, options.maxTicks ?? 6),
      needsNextFrame,
    };
  }

  private updateAxis(run: RunTiming, motion: FrameOptions) {
    const targetEnd = run.isLive
      ? Math.max(motion.now, run.latestEventAt) + PLAYHEAD_MARGIN_MS
      : run.latestEventAt;

    let corrected = false;
    if (this.previousAxis) {
      const axisAdvance = targetEnd - this.previousAxis.targetEnd;
      const clockAdvance = Math.max(0, motion.now - this.previousAxis.drawnAt);
      // A slow frame advances both clocks together. Only a host correction needs easing.
      corrected = axisAdvance < 0 || axisAdvance > clockAdvance;
    }

    this.previousAxis = { drawnAt: motion.now, targetEnd };
    return this.axisEnd.update(targetEnd, corrected, motion);
  }
}

class BarAnimation {
  private readonly start = new AnimatedTime();
  private readonly end = new AnimatedTime();
  private span?: ExecutionSpan;
  private bar?: BarLayout;

  public draw(
    span: ExecutionSpan,
    viewport: { runStart: number; playheadAt: number },
    motion: FrameOptions,
  ) {
    const corrected =
      span.startedAt !== this.span?.startedAt ||
      span.finishedAt !== this.span?.finishedAt;
    this.span = span;

    const end = span.finishedAt ?? viewport.playheadAt;
    const displayedStart = this.start.update(span.startedAt, corrected, motion);
    const displayedEnd = this.end.update(end, corrected, motion);
    const bar = {
      offsetMs: displayedStart - viewport.runStart,
      widthMs: Math.max(0, displayedEnd - displayedStart),
      elapsedMs: Math.max(0, end - span.startedAt),
      isRunning: span.finishedAt === null,
    };

    // Keep finished rows from rerendering every time the playhead moves.
    if (!this.bar || !shallowCompare(this.bar, bar)) {
      this.bar = bar;
    }
    return this.bar;
  }

  public get isSettling() {
    return this.start.isSettling || this.end.isSettling;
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
    { now, reducedMotion }: FrameOptions,
  ) {
    if (corrected && this.displayed !== undefined) {
      this.offsetMs = this.displayed - target;
      this.settlesAt = now + SETTLE_MS;
    }
    if (reducedMotion || now >= this.settlesAt) {
      this.offsetMs = 0;
    }

    const fractionLeft = clamp((this.settlesAt - now) / SETTLE_MS, 0, 1);
    this.displayed = target + this.offsetMs * fractionLeft ** 3;
    return this.displayed;
  }

  public get isSettling() {
    return this.offsetMs !== 0;
  }
}
