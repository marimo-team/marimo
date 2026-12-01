/* Copyright 2026 Marimo. All rights reserved. */

import type { RunId } from "@marimo-team/client/protocol";
import { atom, useAtomValue, useSetAtom } from "jotai";
import {
  type RetainedRun,
  type RunHistory,
  runHistoryAtom,
} from "./run-history-store";

/** Dismissed runs stay hidden while the host keeps updating them. */
const dismissedAtom = atom<ReadonlySet<RunId>>(new Set<RunId>());

const listedRunsAtom = atom((get) =>
  listedRuns(get(runHistoryAtom), get(dismissedAtom)),
);

/** Dismiss one run, or all retained runs when the caller omits the ID. */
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
): readonly RetainedRun[] {
  return [...history.values()].filter(
    (run) => !dismissed.has(run.id) && isListed(run),
  );
}

/**
 * Read visible runs, newest first. Call `dismissRuns(id)` to hide one run or
 * `dismissRuns()` to hide all retained runs, including any still in progress.
 */
export function useRunHistory() {
  return {
    runs: useAtomValue(listedRunsAtom),
    dismissRuns: useSetAtom(dismissRunsAtom),
  };
}
