/* Copyright 2026 Marimo. All rights reserved. */
import { DEFAULT_CELL_NAME } from "@/core/cells/names";
import { CONFIG } from "@/core/notebook/document/__tests__/fixtures";

import { atom } from "jotai";
import { createRef } from "react";
import type * as Protocol from "@marimo-team/client/protocol";
import {
  readNotebook,
  handlesAtom,
  notebookAtom,
  historyAtom,
  scrollKeyAtom,
  type NotebookState,
} from "@/core/cells/cells";
import { SCRATCH_CELL_ID, type CellId } from "@/core/cells/ids";
import { createCellRuntimeState } from "@/core/cells/types";
import {
  createDocumentModel,
  type EditableCell,
  type EditableDocument,
} from "@/core/notebook/document";
import type { Document } from "@/core/notebook/replica";
import { activeDocumentModelAtom } from "@/core/session/active-notebook";
import type { JotaiStore } from "@/core/state/jotai";

export const editorFixtureAtom = atom((get) => readNotebook(get));

export function initialEditorFixture(): NotebookState {
  return {
    cellIds: [],
    cells: new Map(),
    cellRuntime: { [SCRATCH_CELL_ID]: createCellRuntimeState() },
    cellHandles: { [SCRATCH_CELL_ID]: createRef() },
    cellLogs: [],
    history: [],
    scrollKey: null,
  };
}

function fixtureModel(store: JotaiStore) {
  const source = atom<Document | null>(null);
  const model = createDocumentModel({
    store,
    documentAtom: source,
    shownDocumentAtom: source,
    backendAtom: atom(null),
  });
  const lifetime = new AbortController();
  model.start({ signal: lifetime.signal });
  store.set(activeDocumentModelAtom, model);
  return { model, source, lifetime };
}
const models = new WeakMap<JotaiStore, ReturnType<typeof fixtureModel>>();

export function showFixtureDocument(
  store: JotaiStore,
  document: EditableDocument,
) {
  let fixture = models.get(store);
  if (!fixture || store.get(activeDocumentModelAtom) !== fixture.model) {
    fixture?.lifetime.abort();
    fixture = fixtureModel(store);
    models.set(store, fixture);
  }
  const previous = store.get(fixture.source);
  const version = (previous?.revision.version ?? 0) + 1;
  const cells = new Map<CellId, Protocol.CellOutput>();
  for (const id of document.order) {
    const cell = document.cells.get(id);
    if (!cell) {
      continue;
    }
    cells.set(id, {
      ...cell,
      notebook_id: "fixture",
      etag: String(version),
      code_fingerprint: cell.code ?? "",
      version,
    });
  }
  store.set(fixture.source, {
    cells,
    revision: {
      notebook_id: "fixture",
      order: [...document.order],
      app_config: {},
      etag: String(version),
      saved_etag: String(version),
      order_etag: String(version),
      app_config_etag: "0",
      version,
    },
  });
  return fixture.model;
}

/** Seed the document and editor resources used by a component fixture. */
export function seedEditor(
  store: JotaiStore,
  update: NotebookState | ((previous: NotebookState) => NotebookState),
) {
  const previous = store.get(editorFixtureAtom);
  const next = typeof update === "function" ? update(previous) : update;
  let model = store.get(activeDocumentModelAtom);
  if (
    !model ||
    next.cellIds !== previous.cellIds ||
    next.cells !== previous.cells
  ) {
    model = showFixtureDocument(store, {
      order: next.cellIds,
      cells: next.cells,
    });
  }
  store.set(handlesAtom, next.cellHandles);
  store.set(notebookAtom, {
    cellRuntime: next.cellRuntime,
    cellLogs: next.cellLogs,
  });
  store.set(historyAtom, next.history);
  store.set(scrollKeyAtom, next.scrollKey);
  return model;
}

export function createCell({
  id,
  name = DEFAULT_CELL_NAME,
  code = "",
  config = CONFIG,
}: Partial<EditableCell> & { id: CellId }): EditableCell {
  return { id, name, code, config };
}
