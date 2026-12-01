/* Copyright 2026 Marimo. All rights reserved. */

import type {
  CellId,
  ExecutionId,
  ExecutionOutput,
  RunOutput,
  RunStateOutput,
} from "@marimo-team/client/protocol";
import { dequal } from "dequal";
import { atom } from "jotai";
import { selectAtom } from "jotai/utils";
import { useMemo } from "react";
import { isWaitingForInput } from "@/core/executions";
import { completedAt, startedAt } from "@/core/notebook/replica";
import { activeNotebookFrameAtom } from "@/core/session/active-notebook";
import { createKeyedAtomHook } from "@/core/state/create-keyed-atom-hook";
import type { RetainedRun } from "@/components/tracing/run-history-store";
import type { ExecutionSpan, RunTiming } from "./timeline/animation";
import { parseHostTimestamp } from "@/components/tracing/timestamp";

const MAX_SOURCE_PREVIEW_LENGTH = 200;

const hostExecutionsAtom = atom((get) => {
  const frame = get(activeNotebookFrameAtom);
  return frame && get(frame.notebookAtom) ? get(frame.executionsAtom) : null;
});

/**
 * Read a completed run's state from history. An unfinished run has a state
 * here only while the connected notebook reports it.
 */
export const useRunState = createKeyedAtomHook((run: RunOutput | null) =>
  atom((get) =>
    !run || run.state.status === "completed"
      ? run?.state
      : get(hostExecutionsAtom)?.runs.get(run.id)?.state,
  ),
);

/** Live cell executions keyed by ID. A true value means a prompt is pending. */
const useLiveInputStatus = createKeyedAtomHook(
  (members: RetainedRun["executions"]) => {
    const running = [...members.values()].filter(
      ({ record }) =>
        record.cell_id !== null && record.state.status === "running",
    );
    if (running.length === 0) {
      return atom(new Map<ExecutionId, boolean>());
    }
    return selectAtom(
      hostExecutionsAtom,
      (host) => {
        const waiting = new Map<ExecutionId, boolean>();
        for (const { record } of running) {
          const execution = host?.executions.get(record.id);
          if (execution) {
            waiting.set(record.id, isWaitingForInput(execution));
          }
        }
        return waiting;
      },
      dequal,
    );
  },
);

/** A cell execution with the source and links shown in the Runs panel. */
export interface TraceRow {
  readonly record: ExecutionOutput;
  readonly cellId: CellId;
  readonly codePreview: string;
  /** Host start time, or completion or creation time when the start is unknown. */
  readonly timestampMs: number | null;
  readonly isWaitingForInput: boolean;
  /** Null if scratch code caused this execution. Undefined if the cause is absent or unknown. */
  readonly causeCellId: CellId | null | undefined;
}

function executionOrder(row: TraceRow) {
  return row.record.state.status === "queued"
    ? Infinity
    : (row.timestampMs ?? Infinity);
}

function buildRunTrace(
  run: RetainedRun,
  state: RunStateOutput | undefined,
  inputStatus: ReadonlyMap<ExecutionId, boolean>,
  hostTimeOriginMs: number | null,
) {
  const rows: TraceRow[] = [];
  const spans = new Map<ExecutionId, ExecutionSpan>();
  let earliestStart = parseHostTimestamp(
    state && state.status !== "queued" ? state.started_at : null,
  );
  let latestEvent =
    state?.status === "completed"
      ? parseHostTimestamp(state.completed_at)
      : null;

  for (const { record, source } of run.executions.values()) {
    if (record.cell_id === null) {
      continue;
    }
    const started = parseHostTimestamp(startedAt(record));
    const finished = parseHostTimestamp(completedAt(record));
    const waiting = inputStatus.get(record.id);
    const isRunning = state?.status !== "completed" && waiting !== undefined;

    if (started !== null) {
      earliestStart = Math.min(earliestStart ?? started, started);
      if (finished !== null || (isRunning && hostTimeOriginMs !== null)) {
        spans.set(record.id, { startedAtMs: started, completedAtMs: finished });
      }
    }
    const lastEvent = finished ?? started;
    if (lastEvent !== null) {
      latestEvent = Math.max(latestEvent ?? lastEvent, lastEvent);
    }

    const cause = record.caused_by_id;
    rows.push({
      record,
      cellId: record.cell_id,
      codePreview: source?.slice(0, MAX_SOURCE_PREVIEW_LENGTH) ?? "",
      timestampMs: started ?? finished ?? parseHostTimestamp(record.created_at),
      isWaitingForInput: waiting ?? false,
      causeCellId:
        cause === null ? undefined : run.executions.get(cause)?.record.cell_id,
    });
  }
  // Planning order can differ from execution order. Ties keep their stream order.
  rows.sort((a, b) => executionOrder(a) - executionOrder(b));
  const hasLiveRun = state
    ? state.status !== "completed"
    : inputStatus.size > 0;
  const started =
    earliestStart ?? parseHostTimestamp(run.createdAt) ?? latestEvent ?? 0;
  const timing: RunTiming = {
    startedAtMs: started,
    latestEventAtMs: Math.max(started, latestEvent ?? started),
    hostTimeOriginMs:
      earliestStart !== null && hasLiveRun ? hostTimeOriginMs : null,
    spans,
  };
  return { rows, timing };
}

/** Build rows in execution order and bar timings from the timestamps the host reported. */
export function useRunTrace(
  run: RetainedRun,
  state: RunStateOutput | undefined,
  hostTimeOriginMs: number | null,
) {
  const inputStatus = useLiveInputStatus(run.executions);
  return useMemo(
    () => buildRunTrace(run, state, inputStatus, hostTimeOriginMs),
    [run, state, inputStatus, hostTimeOriginMs],
  );
}
