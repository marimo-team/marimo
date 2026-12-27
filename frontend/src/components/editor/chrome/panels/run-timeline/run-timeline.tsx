/* Copyright 2026 Marimo. All rights reserved. */

import type { RunStateOutput } from "@marimo-team/client/protocol";
import { useMediaQuery } from "@uidotdev/usehooks";
import { type CSSProperties, useLayoutEffect, useRef, useState } from "react";
import type { RetainedRun } from "@/components/tracing/run-history-store";
import { useResizeObserver } from "@/hooks/useResizeObserver";
import { ExecutionRow } from "./execution-row";
import {
  type RunTiming,
  TimelineAnimation,
  type TimelineFrame,
} from "./timeline/animation";
import { formatTickLabel } from "./timeline/scale";
import { useRunTrace } from "./use-run-trace";

/** Draw an expanded run on a shared ruler so cell start times and durations can be compared. */
export function RunTimeline({
  run,
  state,
  hostTimeOriginMs,
}: {
  run: RetainedRun;
  state: RunStateOutput | undefined;
  hostTimeOriginMs: number | null;
}) {
  const { rows, timing } = useRunTrace(run, state, hostTimeOriginMs);
  const { frame, axisRef } = useTimeline(timing);
  if (!frame) {
    return null;
  }
  const scale = { "--trace-extent": frame.rangeMs } as CSSProperties;
  return (
    <>
      <div
        className="trace-ruler"
        ref={axisRef}
        style={scale}
        aria-label="Time since run started"
      >
        {frame.ticks.map(({ value, opacity }) => (
          <span
            key={value}
            className="trace-tick"
            style={
              {
                "--trace-offset": value,
                "--trace-opacity": opacity,
              } as CSSProperties
            }
          >
            <span>{formatTickLabel(value)}</span>
          </span>
        ))}
        {frame.playheadMs !== null && (
          <i
            aria-hidden="true"
            className="trace-playhead"
            style={{ "--trace-offset": frame.playheadMs } as CSSProperties}
          />
        )}
      </div>
      <ol
        aria-label="Executions in run order"
        className="trace-rows"
        style={scale}
      >
        {rows.map((row) => (
          <ExecutionRow
            key={row.record.id}
            {...row}
            {...frame.bars.get(row.record.id)}
          />
        ))}
      </ol>
    </>
  );
}

// Adapted from the marimo-team/moku Graph Explainer (Apache-2.0).
function useTimeline(run: RunTiming) {
  const reducedMotion = useMediaQuery("(prefers-reduced-motion: reduce)");
  const [targetTickCount, setTargetTickCount] = useState(2);
  const [animation] = useState(() => new TimelineAnimation());
  const [frame, setFrame] = useState<TimelineFrame | null>(null);
  const axisRef = useRef<HTMLDivElement>(null);

  useResizeObserver({
    ref: axisRef,
    skip: frame === null,
    onResize: ({ width = 0 }) =>
      setTargetTickCount(Math.max(2, Math.floor(width / 56))),
  });

  useLayoutEffect(() => {
    let cancelNextFrame: (() => void) | undefined;

    function draw() {
      const frame = animation.frameAt(run, {
        frameTimeMs: performance.now(),
        targetTickCount,
        reducedMotion,
      });
      setFrame(frame);
      if (!frame.needsNextFrame) {
        return;
      }

      if (reducedMotion) {
        const timer = window.setTimeout(draw, 250);
        cancelNextFrame = () => window.clearTimeout(timer);
      } else {
        const frameId = requestAnimationFrame(draw);
        cancelNextFrame = () => cancelAnimationFrame(frameId);
      }
    }

    draw();
    return () => cancelNextFrame?.();
  }, [animation, run, targetTickCount, reducedMotion]);

  return { frame, axisRef };
}
