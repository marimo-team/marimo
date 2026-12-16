/* Copyright 2026 Marimo. All rights reserved. */

import { atom } from "jotai";
import type { DocumentModel } from "../notebook/document";
import type { NotebookReplica, ReplicaFrame } from "../notebook/replica";

/** The replica owned by the mounted notebook session. */
export const activeNotebookReplicaAtom = atom<NotebookReplica | null>(null);

/** Display state published once per frame by the mounted session. */
export const activeNotebookFrameAtom = atom<ReplicaFrame | null>(null);

/** The identity and operations advertised by the ready notebook. */
export const activeNotebookAtom = atom((get) => {
  const replica = get(activeNotebookReplicaAtom);
  return replica === null ? null : get(replica.notebookAtom);
});

/** The last analysis, kept while the host analyzes a newer revision. */
export const notebookAnalysisAtom = atom((get) => {
  const replica = get(activeNotebookReplicaAtom);
  return (replica && get(replica.analysisAtom)?.analysis) ?? null;
});

/** The document model owned by the mounted notebook session. */
export const activeDocumentModelAtom = atom<DocumentModel | null>(null);

/** The backend of the connected notebook, or null while none is. */
export const activeNotebookBackendAtom = atom((get) => {
  const replica = get(activeNotebookReplicaAtom);
  return replica === null ? null : get(replica.backendAtom);
});

/** The server can send a notebook snapshot before the session attaches. */
export const awaitingRuntimeAtom = atom((get) => {
  const replica = get(activeNotebookReplicaAtom);
  return (
    replica !== null &&
    get(replica.backendAtom)?.expectsRuntime === true &&
    get(replica.notebookAtom) !== null &&
    get(replica.runtimeAtom) === null
  );
});

/**
 * The document the host last confirmed, or null while no notebook is
 * connected. Through a reset it is the document the reset replaced. Facts
 * the host owns read this one, such as permission, the app config, saved
 * state and whether source is available. What the user is editing reads
 * the model's document, which adds this browser's drafts.
 */
export const confirmedDocumentAtom = atom((get) => {
  const replica = get(activeNotebookReplicaAtom);
  return replica === null ? null : get(replica.shownDocumentAtom);
});
