/* Copyright 2026 Marimo. All rights reserved. */

import type {
  CellId,
  ExecutionId,
  ExecutionOutput,
  RunId,
  RunStateOutput,
} from "@marimo-team/client/protocol";
import { dequal } from "dequal";
import { atom } from "jotai";
import { selectAtom } from "jotai/utils";
import { useMemo } from "react";
import {
  completedAt,
  isWaitingForInput,
  type RetainedRun,
  startedAt,
} from "@/core/notebook/replica";
import { activeNotebookFrameAtom } from "@/core/session/active-notebook";
import { createKeyedAtomHook } from "@/core/state/create-keyed-atom-hook";
import { MAX_PREVIEW_LENGTH } from "./run-history";
import type { ExecutionSpan, RunTiming } from "./timeline/animation";
import { timestampMs } from "./timeline/clock";
import { useTimeline } from "./timeline/use-timeline";

const hostExecutionsAtom = atom((get) => {
  const frame = get(activeNotebookFrameAtom);
  return frame && get(frame.notebookAtom) ? get(frame.executionsAtom) : null;
});

const useLiveRunState = createKeyedAtomHook((id: RunId | null) =>
  atom((get) =>
    id === null ? undefined : get(hostExecutionsAtom)?.runs.get(id)?.state,
  ),
);

export function useRunState(run: RetainedRun) {
  const state = run.run?.state;
  const completed = state?.status === "completed" ? state : null;
  const liveState = useLiveRunState(completed ? null : run.id);
  return completed ?? liveState;
}

type LiveStatus = "running" | "waiting";

function liveExecutionsAtom(members: RetainedRun["executions"]) {
  const running = [...members.values()].filter(
    ({ record }) =>
      record.cell_id !== null && record.state.status === "running",
  );
  if (running.length === 0) {
    return atom(new Map<ExecutionId, LiveStatus>());
  }
  return selectAtom(
    hostExecutionsAtom,
    (host) => {
      const statuses = new Map<ExecutionId, LiveStatus>();
      for (const { record } of running) {
        const execution = host?.executions.get(record.id);
        if (execution?.record.state.status === "running") {
          statuses.set(
            record.id,
            isWaitingForInput(execution) ? "waiting" : "running",
          );
        }
      }
      return statuses;
    },
    dequal,
  );
}

const useLiveExecutions = createKeyedAtomHook(liveExecutionsAtom);

export interface TraceRow {
  record: ExecutionOutput;
  cellId: CellId;
  codePreview: string;
  timestamp: number | null;
  isWaiting: boolean;
  causeCellId: CellId | null | undefined;
}

function executionOrder(row: TraceRow) {
  return row.record.state.status === "queued"
    ? Infinity
    : (row.timestamp ?? Infinity);
}

function getTimelineData(
  run: RetainedRun,
  state: RunStateOutput | undefined,
  live: ReadonlyMap<ExecutionId, LiveStatus>,
) {
  const rows: TraceRow[] = [];
  const spans = new Map<ExecutionId, ExecutionSpan>();
  let earliestStart = timestampMs(
    state && state.status !== "queued" ? state.started_at : null,
  );
  let latestEvent =
    state?.status === "completed" ? timestampMs(state.completed_at) : null;

  for (const { record, source } of run.executions.values()) {
    if (record.cell_id === null) {
      continue;
    }
    const started = timestampMs(startedAt(record));
    const finished = timestampMs(completedAt(record));
    const liveStatus = live.get(record.id);
    const isRunning = state?.status !== "completed" && liveStatus !== undefined;

    if (started !== null && (finished !== null || isRunning)) {
      spans.set(record.id, { startedAt: started, finishedAt: finished });
    }

    if (
      started !== null &&
      (earliestStart === null || started < earliestStart)
    ) {
      earliestStart = started;
    }
    const lastEvent = finished ?? started;
    if (
      lastEvent !== null &&
      (latestEvent === null || lastEvent > latestEvent)
    ) {
      latestEvent = lastEvent;
    }

    const cause = record.caused_by_id;
    rows.push({
      record,
      cellId: record.cell_id,
      codePreview: source?.slice(0, MAX_PREVIEW_LENGTH) ?? "",
      timestamp: started ?? finished ?? timestampMs(record.created_at),
      isWaiting: liveStatus === "waiting",
      causeCellId:
        cause === null ? undefined : run.executions.get(cause)?.record.cell_id,
    });
  }
  // Planning order can differ from execution order. Ties keep their stream order.
  rows.sort((a, b) => executionOrder(a) - executionOrder(b));
  const hasLiveRun = state ? state.status !== "completed" : live.size > 0;
  const started =
    earliestStart ?? timestampMs(run.createdAt) ?? latestEvent ?? 0;
  const timing: RunTiming = {
    startedAt: started,
    latestEventAt: Math.max(started, latestEvent ?? started),
    isLive: earliestStart !== null && hasLiveRun,
    spans,
  };
  return { rows, timing };
}

export function useRunTimeline(
  run: RetainedRun,
  state: RunStateOutput | undefined,
) {
  const live = useLiveExecutions(run.executions);
  const { rows, timing } = useMemo(
    () => getTimelineData(run, state, live),
    [run, state, live],
  );
  const { frame, axisRef } = useTimeline(timing);
  return { rows, frame, axisRef };
}
