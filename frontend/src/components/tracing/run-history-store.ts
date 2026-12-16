/* Copyright 2026 Marimo. All rights reserved. */

import type * as Protocol from "@marimo-team/client/protocol";
import { type Atom, atom, type createStore } from "jotai/vanilla";
import {
  completedAt,
  type Document,
  type Executions,
  type NotebookReplica,
  sourceForCell,
  startedAt,
} from "@/core/notebook/replica";
import { parseHostTimestamp } from "./timestamp";

const MAX_RETAINED_RUNS = 50;

/** The last record the session observed for an execution. */
interface RetainedExecution {
  readonly record: Protocol.ExecutionOutput;
  /** Cell source captured while its code fingerprint matched the execution. */
  readonly source: string | undefined;
}

/** A run and the executions this session observed, including those the host has retired. */
export interface RetainedRun {
  readonly id: Protocol.RunId;
  /** Run creation time, or the first observed execution's timestamp if unavailable. */
  readonly createdAt: string | null;
  /** The run's last record. Null when only its executions were reported. */
  readonly run: Protocol.RunOutput | null;
  readonly executions: ReadonlyMap<Protocol.ExecutionId, RetainedExecution>;
}

/**
 * Up to 50 runs with executions, newest first. History retains execution records
 * and matching source. Outputs, console items, and variables stay with the replica.
 */
export type RunHistory = ReadonlyMap<Protocol.RunId, RetainedRun>;

const EMPTY: RunHistory = new Map();

interface SessionRunHistory {
  readonly historyAtom: Atom<RunHistory>;
  readonly timeOriginAtom: Atom<number | null>;
}

/** History and live timing for the mounted editor session, or null when it unmounts. */
export const activeRunHistoryAtom = atom<SessionRunHistory | null>(null);

/**
 * Add this value to `performance.now()` to estimate the current host timestamp
 * in milliseconds. It is null until a queued execution starts on a ready connection.
 */
export const hostTimeOriginAtom = atom((get) => {
  const active = get(activeRunHistoryAtom);
  return active && get(active.timeOriginAtom);
});

/** Run history published by the mounted editor session. */
export const runHistoryAtom = atom((get) => {
  const active = get(activeRunHistoryAtom);
  return active === null ? EMPTY : get(active.historyAtom);
});

function milliseconds(createdAt: string | null): number {
  return createdAt === null ? Number.NEGATIVE_INFINITY : Date.parse(createdAt);
}

function retainRuns(
  history: RunHistory,
  { runs, executions }: Executions,
  document: Document | null,
): RunHistory {
  let next: Map<Protocol.RunId, RetainedRun> | undefined;
  const put = (run: RetainedRun) => {
    next ??= new Map(history);
    next.set(run.id, run);
  };
  // The stream can still report a run that was evicted, which is older than
  // every run kept.
  const oldest =
    history.size < MAX_RETAINED_RUNS
      ? Number.NEGATIVE_INFINITY
      : milliseconds([...history.values()].at(-1)?.createdAt ?? null);
  const changedExecutions = new Map<
    Protocol.RunId,
    Map<Protocol.ExecutionId, RetainedExecution>
  >();
  for (const { record } of executions.values()) {
    const runId = record.run_id;
    if (runId === null) {
      continue;
    }
    const run = history.get(runId);
    const retained = run?.executions.get(record.id);
    const source =
      retained?.source ??
      sourceForCell(
        record,
        record.cell_id === null
          ? undefined
          : document?.cells.get(record.cell_id),
      );
    if (retained?.record === record && retained.source === source) {
      continue;
    }
    let members = changedExecutions.get(runId);
    if (members === undefined) {
      const hostRun = runs.get(runId) ?? run?.run ?? null;
      const createdAt = run
        ? run.createdAt
        : (hostRun?.created_at ??
          record.created_at ??
          startedAt(record) ??
          completedAt(record));
      if (!run && milliseconds(createdAt) <= oldest) {
        continue;
      }
      members = new Map(run?.executions);
      changedExecutions.set(runId, members);
      put({ id: runId, createdAt, run: hostRun, executions: members });
    }
    members.set(record.id, { record, source });
  }
  for (const run of runs.values()) {
    const retained = (next ?? history).get(run.id);
    if (retained !== undefined && retained.run !== run) {
      put({ ...retained, run });
    }
  }
  if (next === undefined || next.size === history.size) {
    return next ?? history;
  }
  // New runs sit after the retained ones, and a snapshot can report them out
  // of order.
  return new Map(
    [...next.values()]
      .toSorted((a, b) => milliseconds(b.createdAt) - milliseconds(a.createdAt))
      .slice(0, MAX_RETAINED_RUNS)
      .map((run) => [run.id, run]),
  );
}

/**
 * Follow a replica until `signal` aborts, even while the Runs panel is closed.
 * Reconnecting to the same notebook preserves its runs. Switching notebooks
 * starts a new history. Live timing resumes after the session observes a fresh start.
 */
export function followRunHistory(
  store: ReturnType<typeof createStore>,
  replica: NotebookReplica,
  signal: AbortSignal,
): SessionRunHistory {
  const timeOriginAtom = atom<number | null>(null);
  const historyAtom = atom<RunHistory>(EMPTY);
  // Read together, so a reset never pairs one notebook's id with another's runs.
  const reportedAtom = atom((get) => ({
    notebookId: get(replica.notebookAtom)?.id ?? null,
    executions: get(replica.executionsAtom),
    document: get(replica.shownDocumentAtom),
  }));
  let lastNotebookId: Protocol.NotebookId | null = null;
  let previousExecutions: Executions["executions"] | undefined;
  function retain() {
    const { notebookId, executions, document } = store.get(reportedAtom);
    const notebookChanged =
      notebookId !== null &&
      lastNotebookId !== null &&
      notebookId !== lastNotebookId;
    const readyExecutions =
      notebookId === null ? undefined : executions.executions;
    if (!readyExecutions || notebookChanged) {
      store.set(timeOriginAtom, null);
    } else if (previousExecutions && previousExecutions !== readyExecutions) {
      // Only live starts can date the host clock. Delivery delays lower the
      // estimate, so keep the largest sample seen on this connection.
      for (const { record } of readyExecutions.values()) {
        if (
          record.state.status === "running" &&
          previousExecutions.get(record.id)?.record.state.status === "queued"
        ) {
          const sample =
            parseHostTimestamp(record.state.started_at) - performance.now();
          store.set(timeOriginAtom, (origin) =>
            origin === null ? sample : Math.max(origin, sample),
          );
        }
      }
    }
    previousExecutions = readyExecutions;
    lastNotebookId = notebookId ?? lastNotebookId;
    store.set(historyAtom, (history) =>
      retainRuns(notebookChanged ? EMPTY : history, executions, document),
    );
  }

  retain();
  signal.addEventListener("abort", store.sub(reportedAtom, retain), {
    once: true,
  });
  return { historyAtom, timeOriginAtom };
}
