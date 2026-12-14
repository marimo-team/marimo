/* Copyright 2026 Marimo. All rights reserved. */

import type { CellId, CellOutput } from "@marimo-team/client/protocol";
import { dequal as isEqual } from "dequal";
import { atom, type createStore } from "jotai";
import { waitForRuntimeRunning } from "../executions";
import { serverTokenAtom } from "../meta/state";
import { runtimeConfigAtom, runtimeManagerAtom } from "../runtime/config";
import type { RuntimeConfig } from "../runtime/types";
import type { StaticNotebookSnapshot } from "../transports/static";
import { activeNotebookReplicaAtom } from "./active-notebook";

type Store = ReturnType<typeof createStore>;

export interface PreviewHost {
  /** Include the revision in the key when admission must pin a saved version. */
  notebookKey: string;
  open(signal: AbortSignal): Promise<RuntimeConfig & { notebookKey: string }>;
}

export interface DeferredPreview {
  host: PreviewHost;
  snapshot: StaticNotebookSnapshot;
}

export const deferredPreviewAtom = atom<DeferredPreview | null>(null);

interface FirstRun {
  snapshot: StaticNotebookSnapshot;
  id: CellId;
}

// A remounted editor must still suppress autorun after the gesture is gone.
type FirstRunState = FirstRun | "consumed" | null;
export const firstRunAtom = atom<FirstRunState>(null);

export function canRunPreviewCell(cell: CellOutput | undefined) {
  return cell?.code != null && !cell.config.disabled;
}

export async function admitPreview(
  store: Store,
  { host, snapshot }: DeferredPreview,
  id: CellId,
  signal: AbortSignal,
) {
  signal.throwIfAborted();
  const saved = snapshot.cells.find((cell) => cell.id === id);
  if (!canRunPreviewCell(saved)) {
    throw new Error("This preview cell cannot run.");
  }
  const { notebookKey, ...runtime } = await host.open(signal);
  signal.throwIfAborted();
  if (notebookKey !== host.notebookKey) {
    throw new Error(
      "The active notebook changed. Open it again to run this cell.",
    );
  }
  store.set(runtimeConfigAtom, runtime);
  await store.get(runtimeManagerAtom).initDeferred(signal);
  signal.throwIfAborted();
  store.set(serverTokenAtom, runtime.serverToken ?? "");
  store.set(firstRunAtom, { snapshot, id });
  store.set(deferredPreviewAtom, null);
}

function matches(saved: CellOutput, live: CellOutput | undefined) {
  return (
    live &&
    saved.code === live.code &&
    saved.name === live.name &&
    isEqual(saved.config, live.config)
  );
}

export async function runAfterAttach(
  store: Store,
  gesture: { current: FirstRunState },
  signal: AbortSignal,
) {
  const pending = gesture.current;
  if (!pending || pending === "consumed") {
    return;
  }
  const replica = store.get(activeNotebookReplicaAtom);
  await waitForRuntimeRunning(store, { attaching: signal });
  if (
    signal.aborted ||
    !replica ||
    store.get(activeNotebookReplicaAtom) !== replica ||
    gesture.current !== pending
  ) {
    return;
  }
  // Consume before dispatch. Reconnects and lost replies must never replay a Run.
  gesture.current = "consumed";
  const doc = store.get(replica.documentAtom);
  const backend = store.get(replica.backendAtom);
  const { id, snapshot } = pending;
  const cell = doc?.cells.get(id);
  // Dependencies can change even when the requested cell is identical.
  if (
    !doc ||
    !cell ||
    !backend ||
    !isEqual(snapshot.document.order, doc.revision.order) ||
    !snapshot.cells.every((saved) => matches(saved, doc.cells.get(saved.id)))
  ) {
    throw new Error(
      "The saved notebook has changed. Review the live cells before running.",
    );
  }
  const reply = await backend.notebook(doc.revision.notebook_id).run({
    cells: [{ id, etag: cell.etag }],
    signal,
  });
  if (!reply.ok) {
    throw new Error(reply.problem.detail ?? reply.problem.title);
  }
}
