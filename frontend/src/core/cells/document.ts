/* Copyright 2026 Marimo. All rights reserved. */

import { atom } from "jotai";
import { createRef } from "react";
import { type DocumentModel, selectOrder } from "../notebook/document";
import { Objects } from "@/utils/objects";
import { store, type JotaiStore } from "../state/jotai";
import { activeDocumentModelAtom } from "../session/active-notebook";
import {
  handlesAtom,
  runtimesAtom,
  notebookAtom,
  releaseCellAtoms,
} from "./cells";
import { type CellId, SCRATCH_CELL_ID } from "./ids";
import { followColumnsAtom } from "./layout";
import { createCellRuntimeState } from "./types";

/** Allocate editor resources on insertion and release them on local or remote deletion. */
const syncEditorCellsAtom = atom(null, (get, set, order: readonly CellId[]) => {
  const current = get(handlesAtom);
  const present = new Set([...order, SCRATCH_CELL_ID]);
  const added = [...present].filter((id) => !current[id]);
  const removed = new Set(
    Objects.keys(current).filter((id) => !present.has(id)),
  );
  if (!added.length && !removed.size) {
    return;
  }
  const handles: typeof current = {};
  const runtimes = Objects.filter(
    get(runtimesAtom),
    (_, id) => !removed.has(id),
  );
  for (const id of present) {
    handles[id] = current[id] ?? createRef();
    runtimes[id] ??= createCellRuntimeState();
  }
  for (const id of removed) {
    releaseCellAtoms(id);
  }
  set(handlesAtom, handles);
  set(notebookAtom, (state) => ({ ...state, cellRuntime: runtimes }));
});

/** Maintain editor resources and column identities for this session's document. */
export function watchEditorDocument({
  store,
  model,
  onOrderChange,
  signal,
}: {
  store: JotaiStore;
  model: Pick<DocumentModel, "documentAtom">;
  onOrderChange?: (order: readonly CellId[]) => void;
  signal: AbortSignal;
}) {
  const orderAtom = selectOrder(model.documentAtom);
  const updateOrder = () => {
    const order = store.get(orderAtom);
    if (order === null) {
      return;
    }
    store.set(syncEditorCellsAtom, order);
    onOrderChange?.(order);
  };
  const updateColumns = () => {
    const document = store.get(model.documentAtom);
    if (document) {
      store.set(followColumnsAtom, document);
    }
  };
  const stopOrder = store.sub(orderAtom, updateOrder);
  const stopColumns = store.sub(model.documentAtom, updateColumns);
  signal.addEventListener(
    "abort",
    () => {
      stopOrder();
      stopColumns();
    },
    { once: true },
  );
  updateOrder();
  updateColumns();
}

// Commands that read the document on the host -------------------------------

/**
 * Send this client's edits to the host before a command that reads them
 * there. Without a document or a backend, as on a static page, there is
 * nothing to send and the command proceeds.
 */
export async function flushDocument(): Promise<void> {
  const model = store.get(activeDocumentModelAtom);
  if (
    model === null ||
    store.get(model.syncStatusAtom).status === "unavailable"
  ) {
    return;
  }
  await model.flush();
}
