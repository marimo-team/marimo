/* Copyright 2026 Marimo. All rights reserved. */

import type { RunId } from "@marimo-team/client/protocol";
import { atom, useAtomValue, useSetAtom } from "jotai";
import { runHistoryAtom } from "./run-history-store";

/** Dismissed runs stay hidden while the host keeps updating them. */
const dismissedAtom = atom<ReadonlySet<RunId>>(new Set<RunId>());

const PURE_MARKDOWN = /^mo\.md\(\s*r?('''|""")/;

const listedRunsAtom = atom((get) => {
  const dismissed = get(dismissedAtom);
  return [...get(runHistoryAtom).values()].filter((run) => {
    if (dismissed.has(run.id)) {
      return false;
    }
    for (const { record, source } of run.executions.values()) {
      if (record.cell_id !== null && !PURE_MARKDOWN.test(source ?? "")) {
        return true;
      }
    }
    return false;
  });
});

/** Dismiss one run, or all retained runs when the caller omits the ID. */
const dismissRunsAtom = atom(null, (get, set, id?: RunId) => {
  const history = get(runHistoryAtom);
  // Forget dismissed IDs once their runs have left the history.
  const dismissed =
    id === undefined
      ? history.keys()
      : [...get(dismissedAtom), id].filter((runId) => history.has(runId));
  set(dismissedAtom, new Set(dismissed));
});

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
