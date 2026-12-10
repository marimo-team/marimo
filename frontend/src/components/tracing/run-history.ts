/* Copyright 2026 Marimo. All rights reserved. */

import type { RunId } from "@marimo-team/client/protocol";
import { atom, useSetAtom } from "jotai";
import { createKeyedAtomHook } from "@/core/state/create-keyed-atom-hook";
import {
  type RetainedRun,
  type RunHistory,
  runHistoryAtom,
} from "./run-history-store";

export const MAX_RUNS = 50;
export const MAX_PREVIEW_LENGTH = 200;

/** Dismissed runs stay hidden while the host keeps updating them. */
const dismissedAtom = atom<ReadonlySet<RunId>>(new Set<RunId>());

const useListedRuns = createKeyedAtomHook((limit: number) =>
  atom((get) => listedRuns(get(runHistoryAtom), get(dismissedAtom), limit)),
);

/** Dismiss one run, or every run without an id. */
const dismissRunsAtom = atom(null, (get, set, id?: RunId) => {
  const history = get(runHistoryAtom);
  const dismissed = new Set<RunId>(id === undefined ? history.keys() : [id]);
  for (const previous of get(dismissedAtom)) {
    // A run the history has dropped cannot return.
    if (history.has(previous)) {
      dismissed.add(previous);
    }
  }
  set(dismissedAtom, dismissed);
});

function isPureMarkdown(source: string | undefined): boolean {
  return source !== undefined && /^mo\.md\(\s*r?('''|""")/.test(source);
}

/** A run is worth listing once a cell other than pure markdown executes in it. */
function isListed(run: RetainedRun): boolean {
  for (const { record, source } of run.executions.values()) {
    if (record.cell_id !== null && !isPureMarkdown(source)) {
      return true;
    }
  }
  return false;
}

/** The latest runs the panel lists, newest first. */
export function listedRuns(
  history: RunHistory,
  dismissed: ReadonlySet<RunId>,
  limit = MAX_RUNS,
): readonly RetainedRun[] {
  return [...history.values()]
    .filter((run) => !dismissed.has(run.id) && isListed(run))
    .slice(0, limit);
}

/** The listed runs and a function that dismisses one of them, or all. */
export function useRunHistory({ limit = MAX_RUNS } = {}) {
  return {
    runs: useListedRuns(limit),
    remove: useSetAtom(dismissRunsAtom),
  };
}
