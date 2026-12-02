/* Copyright 2026 Marimo. All rights reserved. */

import { type Atom, atom, type createStore } from "jotai/vanilla";
import type { NotebookReplica } from "./replica";
import { oncePerFrame } from "./once-per-frame";
import { createRunHistory, type RunHistory } from "./run-history";

/** The replica atoms a frame republishes, which a replica and a frame both have. */
export type FrameSource = Pick<
  NotebookReplica,
  | "notebookAtom"
  | "generationAtom"
  | "hostTimeOriginAtom"
  | "documentAtom"
  | "shownDocumentAtom"
  | "analysisAtom"
  | "executionsAtom"
  | "resultsAtom"
  | "runtimeAtom"
>;

export type ReplicaFrame = FrameSource & {
  /** Runs reported while the frame followed its replica, kept after the host removes them. */
  readonly runHistoryAtom: Atom<RunHistory>;
};

/** The replica's display atoms and its run history, republished together once per frame. */
export function createReplicaFrame(
  store: ReturnType<typeof createStore>,
  replica: FrameSource,
  { signal }: { signal: AbortSignal },
): ReplicaFrame {
  const runHistoryAtom = createRunHistory(store, replica, { signal });
  const currentAtom = atom((get) => ({
    notebook: get(replica.notebookAtom),
    generation: get(replica.generationAtom),
    hostTimeOrigin: get(replica.hostTimeOriginAtom),
    document: get(replica.documentAtom),
    shownDocument: get(replica.shownDocumentAtom),
    analysis: get(replica.analysisAtom),
    executions: get(replica.executionsAtom),
    results: get(replica.resultsAtom),
    runtime: get(replica.runtimeAtom),
    runHistory: get(runHistoryAtom),
  }));
  const frameAtom = atom(store.get(currentAtom));
  const publish = oncePerFrame(
    () => store.set(frameAtom, store.get(currentAtom)),
    { signal },
  );
  if (!signal.aborted) {
    const unsubscribe = store.sub(currentAtom, publish);
    signal.addEventListener("abort", unsubscribe, { once: true });
  }
  return {
    notebookAtom: atom((get) => get(frameAtom).notebook),
    generationAtom: atom((get) => get(frameAtom).generation),
    hostTimeOriginAtom: atom((get) => get(frameAtom).hostTimeOrigin),
    documentAtom: atom((get) => get(frameAtom).document),
    shownDocumentAtom: atom((get) => get(frameAtom).shownDocument),
    analysisAtom: atom((get) => get(frameAtom).analysis),
    executionsAtom: atom((get) => get(frameAtom).executions),
    resultsAtom: atom((get) => get(frameAtom).results),
    runtimeAtom: atom((get) => get(frameAtom).runtime),
    runHistoryAtom: atom((get) => get(frameAtom).runHistory),
  };
}
