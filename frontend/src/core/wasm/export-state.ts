/* Copyright 2026 Marimo. All rights reserved. */

import { atom } from "jotai";
import type { ReadCodeResponse } from "@/core/network/types";
import {
  activeDocumentModelAtom,
  confirmedDocumentAtom,
} from "@/core/session/active-notebook";
import { store } from "@/core/state/jotai";

type NotebookSource = NonNullable<ReadCodeResponse["source"]>;

export const notebookExportStateAtom = atom((get) => {
  const model = get(activeDocumentModelAtom);
  const confirmed = get(confirmedDocumentAtom);
  if (!model || !confirmed) {
    return null;
  }
  return {
    model,
    notebookId: confirmed.revision.notebook_id,
    etag: confirmed.revision.etag,
    hasPendingEdits: get(model.hasPendingEditsAtom),
  };
});

type ExportState = NonNullable<ReturnType<typeof notebookExportStateAtom.read>>;
const observedNotebookAtom = atom<ExportState | null>(null);
const exportedNotebookAtom = atom<NotebookSource | null>(null);

export const observeNotebookExportAtom = atom(null, (get, set) => {
  const current = get(notebookExportStateAtom);
  if (!current) {
    return;
  }
  const previous = get(observedNotebookAtom);
  if (
    current.model !== previous?.model ||
    current.notebookId !== previous.notebookId
  ) {
    set(exportedNotebookAtom, {
      notebookId: current.notebookId,
      etag: current.etag,
    });
  }
  set(observedNotebookAtom, current);
});

export const notebookNeedsExportAtom = atom((get) => {
  const current = get(notebookExportStateAtom) ?? get(observedNotebookAtom);
  const exported = get(exportedNotebookAtom);
  return (
    current !== null &&
    exported !== null &&
    current.notebookId === exported.notebookId &&
    (current.hasPendingEdits || current.etag !== exported.etag)
  );
});

/** Record only source that was successfully handed to the browser to download. */
export function recordNotebookExport(source: ReadCodeResponse["source"]): void {
  const current =
    store.get(notebookExportStateAtom) ?? store.get(observedNotebookAtom);
  if (source && current?.notebookId === source.notebookId) {
    store.set(exportedNotebookAtom, source);
  }
}
