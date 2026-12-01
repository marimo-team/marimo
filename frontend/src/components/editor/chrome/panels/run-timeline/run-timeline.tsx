/* Copyright 2026 Marimo. All rights reserved. */

import type { RunStateOutput } from "@marimo-team/client/protocol";
import type { CSSProperties } from "react";
import type { RetainedRun } from "@/core/notebook/replica";
import { ExecutionRow } from "./execution-row";
import { timelineLabel } from "./timeline/scale";
import { useRunTimeline } from "./use-run-trace";

export function RunTimeline({
  run,
  state,
}: {
  run: RetainedRun;
  state: RunStateOutput | undefined;
}) {
  const { rows, frame, axisRef } = useRunTimeline(run, state);
  if (!frame) {
    return null;
  }
  const ticks = frame.ticks.map(({ value, opacity }) => ({
    value,
    style: { left: `${(value / frame.rangeMs) * 100}%`, opacity },
  }));
  return (
    <div
      className="trace-chart"
      style={{ "--trace-extent": frame.rangeMs } as CSSProperties}
    >
      <div
        className="trace-axis"
        ref={axisRef}
        aria-label="Time since run started"
      >
        {ticks.map(({ value, style }) => (
          <span key={value} style={style}>
            {timelineLabel(value)}
          </span>
        ))}
      </div>
      <div className="trace-grid" aria-hidden="true">
        {ticks.map(({ value, style }) => (
          <i key={value} style={style} />
        ))}
      </div>
      <ol aria-label="Executions in run order" className="trace-rows">
        {rows.map((row) => (
          <ExecutionRow
            key={row.record.id}
            {...row}
            bar={frame.bars.get(row.record.id)}
          />
        ))}
      </ol>
      {frame.playheadPercent !== null && (
        <div className="trace-overlay" aria-hidden="true">
          <i
            className="trace-playhead"
            style={{ left: `${frame.playheadPercent}%` }}
          />
        </div>
      )}
    </div>
  );
}
