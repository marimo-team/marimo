/* Copyright 2026 Marimo. All rights reserved. */

import { dequal as isEqual } from "dequal";
import { atom } from "jotai";
import type { DocumentModel, EditableDocument } from "@/core/notebook/document";
import type { Document } from "@/core/notebook/replica";
import {
  activeDocumentModelAtom,
  confirmedDocumentAtom,
} from "@/core/session/active-notebook";
import { store } from "@/core/state/jotai";
import { filenameAtom } from "@/core/saving/file-state";
import { toAbsolutePath } from "@/utils/pathUtils";
import { PyodideRouter } from "./router";
import { WasmFileSystem } from "./worker/fs";
import { isWasm } from "./utils";

interface NotebookExportSnapshot {
  model: DocumentModel;
  notebookId: string;
  document: EditableDocument;
  appConfig: Document["revision"]["app_config"];
}

export const notebookExportSnapshotAtom = atom<NotebookExportSnapshot | null>(
  (get) => {
    const model = get(activeDocumentModelAtom);
    const confirmed = get(confirmedDocumentAtom);
    const document = model && get(model.documentAtom);
    if (!model || !confirmed || !document) {
      return null;
    }
    return {
      model,
      notebookId: confirmed.revision.notebook_id,
      document,
      appConfig: confirmed.revision.app_config,
    };
  },
);

const exportedNotebookAtom = atom<NotebookExportSnapshot | null>(null);
const observedNotebookAtom = atom<NotebookExportSnapshot | null>(null);

export const initializeNotebookExportAtom = atom(null, (get, set) => {
  const current = get(notebookExportSnapshotAtom);
  const previous = get(exportedNotebookAtom);
  if (current) {
    set(observedNotebookAtom, current);
  }
  if (
    current &&
    (previous?.model !== current.model ||
      previous.notebookId !== current.notebookId)
  ) {
    set(exportedNotebookAtom, current);
  }
});

export const notebookNeedsExportAtom = atom((get) => {
  const current = get(notebookExportSnapshotAtom) ?? get(observedNotebookAtom);
  const exported = get(exportedNotebookAtom);
  if (
    !current ||
    !exported ||
    current.model !== exported.model ||
    current.notebookId !== exported.notebookId
  ) {
    return false;
  }
  return (
    !sameSource(current.document, exported.document) ||
    !isEqual(current.appConfig, exported.appConfig)
  );
});

function sameSource(
  current: EditableDocument,
  exported: EditableDocument,
): boolean {
  return (
    isEqual(current.order, exported.order) &&
    current.order.every((id) => {
      const cell = current.cells.get(id);
      const previous = exported.cells.get(id);
      return (
        cell === previous ||
        (cell !== undefined &&
          previous !== undefined &&
          cell.code === previous.code &&
          cell.name === previous.name &&
          isEqual(cell.config, previous.config))
      );
    })
  );
}

export async function withNotebookSourceDownload<T>(
  download: () => Promise<T>,
  path?: string,
): Promise<T> {
  const isNotebookSource =
    isWasm() && (path === undefined || isActiveNotebookPath(path));
  const snapshot = isNotebookSource
    ? store.get(notebookExportSnapshotAtom)
    : null;
  const result = await download();
  if (snapshot) {
    const current = store.get(notebookExportSnapshotAtom);
    if (
      current?.model === snapshot.model &&
      current.notebookId === snapshot.notebookId
    ) {
      store.set(exportedNotebookAtom, snapshot);
    }
  }
  return result;
}

function isActiveNotebookPath(path: string): boolean {
  const filename =
    store.get(filenameAtom) ??
    PyodideRouter.getFilename() ??
    WasmFileSystem.NOTEBOOK_FILENAME;
  return (
    toAbsolutePath(path, WasmFileSystem.HOME_DIR) ===
    toAbsolutePath(filename, WasmFileSystem.HOME_DIR)
  );
}
