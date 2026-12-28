/* Copyright 2026 Marimo. All rights reserved. */

import type * as Protocol from "@marimo-team/client/protocol";
import { atom, createStore } from "jotai";
import { describe, expect, it } from "vitest";
import { partial } from "@/__mocks__/partial";
import type { DocumentModel } from "@/core/notebook/document";
import type { Document, NotebookReplica } from "@/core/notebook/replica";
import {
  activeDocumentModelAtom,
  activeNotebookReplicaAtom,
} from "@/core/session/active-notebook";
import { initialLayoutState, layoutStateAtom } from "../../layout/state";
import { documentVersionAtom, needsSaveAtom, savedLayoutAtom } from "../state";

function revision(
  overrides: Partial<Protocol.DocumentOutput> = {},
): Protocol.DocumentOutput {
  return {
    notebook_id: "nb",
    order: [],
    app_config: {},
    etag: "v2",
    saved_etag: "v2",
    order_etag: "order",
    app_config_etag: "config",
    version: 2,
    ...overrides,
  };
}

function connect(
  store: ReturnType<typeof createStore>,
  document: Document | null,
  hasPendingEdits = false,
) {
  store.set(
    activeNotebookReplicaAtom,
    partial<NotebookReplica>({ shownDocumentAtom: atom(document) }, "replica"),
  );
  store.set(
    activeDocumentModelAtom,
    partial<DocumentModel>(
      { hasPendingEditsAtom: atom(hasPendingEdits) },
      "model",
    ),
  );
}

describe("needsSaveAtom", () => {
  it("is false without a connected document", () => {
    const store = createStore();
    expect(store.get(needsSaveAtom)).toBe(false);
    expect(store.get(documentVersionAtom)).toBeNull();
    connect(store, null);
    expect(store.get(needsSaveAtom)).toBe(false);
  });

  it("compares the host's etag with what it last wrote", () => {
    const store = createStore();
    connect(store, { revision: revision(), cells: new Map() });
    expect(store.get(needsSaveAtom)).toBe(false);
    expect(store.get(documentVersionAtom)).toBe(2);
    connect(store, { revision: revision({ etag: "v3" }), cells: new Map() });
    expect(store.get(needsSaveAtom)).toBe(true);
  });

  it("treats a document never written as unsaved", () => {
    const store = createStore();
    connect(store, {
      revision: revision({ saved_etag: null }),
      cells: new Map(),
    });
    expect(store.get(needsSaveAtom)).toBe(true);
  });

  it("counts local edits even when the confirmed revision is saved", () => {
    const store = createStore();
    connect(store, { revision: revision(), cells: new Map() }, true);
    expect(store.get(needsSaveAtom)).toBe(true);
  });

  it("compares the layout with the one last saved", () => {
    const store = createStore();
    connect(store, { revision: revision(), cells: new Map() });
    store.set(layoutStateAtom, {
      selectedLayout: "grid",
      layoutData: { grid: null },
    });
    expect(store.get(needsSaveAtom)).toBe(false);
    store.set(savedLayoutAtom, initialLayoutState());
    expect(store.get(needsSaveAtom)).toBe(true);
    store.set(savedLayoutAtom, {
      selectedLayout: "grid",
      layoutData: { grid: null },
    });
    expect(store.get(needsSaveAtom)).toBe(false);
  });
});
