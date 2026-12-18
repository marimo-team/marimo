/* Copyright 2026 Marimo. All rights reserved. */
import { atom } from "jotai";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  DocumentModel,
  DocumentSyncStatus,
} from "@/core/notebook/document";
import { store } from "@/core/state/jotai";
import { activeDocumentModelAtom } from "@/core/session/active-notebook";
import { flushDocument } from "../document";
import { setupNotebook } from "./harness";
import {
  cell,
  document as fixture,
  withCells,
} from "@/core/notebook/document/__tests__/fixtures";
import { cellId } from "@/__tests__/branded";
import { cellIdsAtom, documentCellAtom, cellHandleAtom } from "../cells";

it("reads document fields directly and releases the editor when its cell leaves", () => {
  const stops: (() => void)[] = [];
  try {
    const { store, host } = setupNotebook(stops);
    const id = cellId("c1");
    const cellAtom = documentCellAtom(id);
    const originalHandle = store.get(cellHandleAtom(id));
    expect(originalHandle).toBeDefined();
    host(
      withCells(fixture(), {
        c1: cell("c1", "", { code: null, name: "renamed" }),
      }),
    );
    expect(store.get(cellAtom)).toMatchObject({
      code: null,
      name: "renamed",
    });
    expect(store.get(cellHandleAtom(id))).toBe(originalHandle);
    host(withCells(fixture(), { c1: null }));
    expect(store.get(cellIdsAtom)).toEqual(["c2"]);
    expect(documentCellAtom(id)).not.toBe(cellAtom);
    expect(store.get(cellHandleAtom(id))).toBeUndefined();
  } finally {
    stops.forEach((stop) => stop());
  }
});
describe("flushing before host commands", () => {
  const model = {
    syncStatusAtom: atom<DocumentSyncStatus>({ status: "idle" }),
    flush: vi.fn<() => Promise<never>>(),
    retry: vi.fn<() => Promise<never>>(),
  } as unknown as DocumentModel;

  beforeEach(() => {
    vi.mocked(model.flush).mockReset();
    vi.mocked(model.retry).mockReset();
    store.set(activeDocumentModelAtom, model);
  });

  afterEach(() => {
    store.set(activeDocumentModelAtom, null);
  });

  it("flushes the session's model, or nothing without one", async () => {
    vi.mocked(model.flush).mockResolvedValue(undefined as never);
    await flushDocument();
    expect(model.flush).toHaveBeenCalledOnce();

    store.set(activeDocumentModelAtom, null);
    await expect(flushDocument()).resolves.toBeUndefined();
  });
});
