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

/** The most runs kept. Past it, the oldest leave first. */
const MAX_RETAINED_RUNS = 50;

/** An execution's last record, with the source it ran. */
interface RetainedExecution {
  readonly record: Protocol.ExecutionOutput;
  /** Undefined unless the confirmed cell had the execution's fingerprint while it was reported. */
  readonly source: string | undefined;
}

/** A run and every execution reported for it. */
export interface RetainedRun {
  readonly id: Protocol.RunId;
  /** When the run was created, or else the time its first reported execution gives. */
  readonly createdAt: string | null;
  /** The run's last record. Null when only its executions were reported. */
  readonly run: Protocol.RunOutput | null;
  readonly executions: ReadonlyMap<Protocol.ExecutionId, RetainedExecution>;
}

/**
 * Runs with executions, newest first, kept after the host removes them.
 *
 * Outputs, console items, and variables still leave with their execution.
 */
export type RunHistory = ReadonlyMap<Protocol.RunId, RetainedRun>;

const EMPTY: RunHistory = new Map();

export const activeRunHistoryAtom = atom<Atom<RunHistory> | null>(null);

/** Run history published by the mounted editor session. */
export const runHistoryAtom = atom((get) => {
  const active = get(activeRunHistoryAtom);
  return active === null ? EMPTY : get(active);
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

/** Keep run history for the session, including while the panel is closed. */
export function followRunHistory(
  store: ReturnType<typeof createStore>,
  replica: NotebookReplica,
  signal: AbortSignal,
): Atom<RunHistory> {
  const historyAtom = atom<RunHistory>(EMPTY);
  // Read together, so a reset never pairs one notebook's id with another's runs.
  const reportedAtom = atom((get) => ({
    notebookId: get(replica.notebookAtom)?.id ?? null,
    executions: get(replica.executionsAtom),
    document: get(replica.shownDocumentAtom),
  }));
  let followed: Protocol.NotebookId | null = null;

  function retain() {
    const { notebookId, executions, document } = store.get(reportedAtom);
    // A null id during reconnect keeps the previous notebook's history.
    const switched =
      notebookId !== null && followed !== null && notebookId !== followed;
    followed = notebookId ?? followed;
    store.set(historyAtom, (history) =>
      retainRuns(switched ? EMPTY : history, executions, document),
    );
  }

  retain();
  signal.addEventListener("abort", store.sub(reportedAtom, retain), {
    once: true,
  });
  return historyAtom;
}
