/* Copyright 2026 Marimo. All rights reserved. */

import { atom, type createStore } from "jotai/vanilla";
import type { NotebookReplica } from "./replica";
import { oncePerFrame } from "./once-per-frame";

export type FrameSource = Pick<
  NotebookReplica,
  | "notebookAtom"
  | "generationAtom"
  | "documentAtom"
  | "shownDocumentAtom"
  | "analysisAtom"
  | "executionsAtom"
  | "resultsAtom"
  | "modelDraftsAtom"
  | "modelsAtom"
  | "runtimeAtom"
>;

export interface ReplicaFrame extends FrameSource {
  /** Publish pending state before an operation reads the rendered notebook. */
  flush(): void;
}

/** The replica's display atoms, republished together once per frame. */
export function createReplicaFrame(
  store: ReturnType<typeof createStore>,
  replica: FrameSource,
  { signal }: { signal: AbortSignal },
): ReplicaFrame {
  const currentAtom = atom((get) => ({
    notebook: get(replica.notebookAtom),
    generation: get(replica.generationAtom),
    document: get(replica.documentAtom),
    shownDocument: get(replica.shownDocumentAtom),
    analysis: get(replica.analysisAtom),
    executions: get(replica.executionsAtom),
    results: get(replica.resultsAtom),
    drafts: get(replica.modelDraftsAtom),
    models: get(replica.modelsAtom),
    runtime: get(replica.runtimeAtom),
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
    flush: publish.flush,
    notebookAtom: atom((get) => get(frameAtom).notebook),
    generationAtom: atom((get) => get(frameAtom).generation),
    documentAtom: atom((get) => get(frameAtom).document),
    shownDocumentAtom: atom((get) => get(frameAtom).shownDocument),
    analysisAtom: atom((get) => get(frameAtom).analysis),
    executionsAtom: atom((get) => get(frameAtom).executions),
    resultsAtom: atom((get) => get(frameAtom).results),
    modelDraftsAtom: atom((get) => get(frameAtom).drafts),
    modelsAtom: atom((get) => get(frameAtom).models),
    runtimeAtom: atom((get) => get(frameAtom).runtime),
  };
}
