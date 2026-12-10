/* Copyright 2026 Marimo. All rights reserved. */

import type * as Protocol from "@marimo-team/client/protocol";
import { type Atom, atom, type createStore, type Setter } from "jotai/vanilla";
import {
  completedAt,
  type Document,
  type Execution,
  type Executions,
  type NotebookReplica,
  sourceForCell,
  startedAt,
} from "@/core/notebook/replica";

/** The most runs kept. Past it, the oldest leave first. */
const MAX_RETAINED_RUNS = 200;

/** An execution's last record, with the source it ran. */
export interface RetainedExecution {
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

type DraftMembers = WeakMap<
  RetainedRun["executions"],
  Map<Protocol.ExecutionId, RetainedExecution>
>;

/** The records the history reads from the stream's executions. */
type Reported = Pick<Executions, "runs"> & {
  readonly executions: ReadonlyMap<
    Protocol.ExecutionId,
    Pick<Execution, "record">
  >;
};

function milliseconds(createdAt: string | null): number {
  return createdAt === null ? Number.NEGATIVE_INFINITY : Date.parse(createdAt);
}

/** Capture the reported records. Only unpublished member maps can be reused. */
export function retainRuns(
  history: RunHistory,
  { runs, executions }: Reported,
  document: Document | null,
  limit: number,
  drafts: DraftMembers = new WeakMap(),
): RunHistory {
  let next: Map<Protocol.RunId, RetainedRun> | undefined;
  const put = (run: RetainedRun) => {
    next ??= new Map(history);
    next.set(run.id, run);
  };
  // The stream can still report a run that was evicted, which is older than
  // every run kept.
  const oldest =
    history.size < limit
      ? Number.NEGATIVE_INFINITY
      : milliseconds([...history.values()].at(-1)?.createdAt ?? null);
  for (const { record } of executions.values()) {
    const runId = record.run_id;
    if (runId === null) {
      continue;
    }
    const run = (next ?? history).get(runId);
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
    let members = run && drafts.get(run.executions);
    if (members === undefined) {
      const createdAt = run
        ? run.createdAt
        : (runs.get(runId)?.created_at ??
          record.created_at ??
          startedAt(record) ??
          completedAt(record));
      if (run === undefined && milliseconds(createdAt) <= oldest) {
        continue;
      }
      members = new Map(run?.executions);
      drafts.set(members, members);
      put({ id: runId, createdAt, run: run?.run ?? null, executions: members });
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
      .slice(0, limit)
      .map((run) => [run.id, run]),
  );
}

/**
 * Retain executions as they arrive and publish them with the editor frame.
 *
 * The history reads the replica itself. A frame can miss an execution that
 * arrives and leaves between two of its publications.
 */
export function followRunHistory(
  store: ReturnType<typeof createStore>,
  replica: Pick<
    NotebookReplica,
    "notebookAtom" | "executionsAtom" | "shownDocumentAtom"
  >,
  {
    signal,
    limit = MAX_RETAINED_RUNS,
  }: { signal: AbortSignal; limit?: number },
): (set: Setter) => void {
  if (signal.aborted) {
    return () => undefined;
  }
  let history = EMPTY;
  let drafts: DraftMembers = new WeakMap();
  // Read together, so a reset never pairs one notebook's id with another's runs.
  const reportedAtom = atom((get) => ({
    notebookId: get(replica.notebookAtom)?.id ?? null,
    executions: get(replica.executionsAtom),
    document: get(replica.shownDocumentAtom),
  }));
  let followed: Protocol.NotebookId | null = null;

  function retain() {
    const { notebookId, executions, document } = store.get(reportedAtom);
    // The id is null while disconnected or resetting, which keeps the history.
    if (notebookId !== null && notebookId !== followed) {
      history = followed === null ? history : EMPTY;
      followed = notebookId;
    }
    history = retainRuns(history, executions, document, limit, drafts);
  }

  function snapshot() {
    // Future updates must copy any member maps a reader can already see.
    drafts = new WeakMap();
    return history;
  }

  retain();
  const historyAtom = atom(snapshot());
  const unsubscribe = store.sub(reportedAtom, retain);
  store.set(activeRunHistoryAtom, historyAtom);
  signal.addEventListener(
    "abort",
    () => {
      unsubscribe();
      if (store.get(activeRunHistoryAtom) === historyAtom) {
        store.set(activeRunHistoryAtom, null);
      }
    },
    { once: true },
  );
  return (set) => set(historyAtom, snapshot());
}
