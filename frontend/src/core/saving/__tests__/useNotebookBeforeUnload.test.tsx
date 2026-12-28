/* Copyright 2026 Marimo. All rights reserved. */

import { act, cleanup, renderHook } from "@testing-library/react";
import { atom, Provider } from "jotai";
import type { PropsWithChildren } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cellId } from "@/__tests__/branded";
import { partial } from "@/__mocks__/partial";
import { MockRequestClient } from "@/__mocks__/requests";
import { downloadFile } from "@/components/editor/file-tree/download";
import { exportNotebook } from "@/components/editor/actions/export-dialog/export-notebook";
import { DEFAULT_EXPORT_OPTIONS } from "@/components/editor/actions/export-dialog/state";
import { initialModeAtom } from "@/core/mode";
import { requestClientAtom } from "@/core/network/requests";
import type { ReadCodeResponse } from "@/core/network/types";
import { createDocumentModel } from "@/core/notebook/document";
import { document } from "@/core/notebook/document/__tests__/fixtures";
import { createTestHost } from "@/core/notebook/document/__tests__/test-host";
import { fakeBackend } from "@/core/notebook/replica/__tests__/fixtures";
import type { Document, NotebookReplica } from "@/core/notebook/replica";
import {
  activeDocumentModelAtom,
  activeNotebookReplicaAtom,
} from "@/core/session/active-notebook";
import { store } from "@/core/state/jotai";
import { isWasm } from "@/core/wasm/utils";
import { Deferred } from "@/utils/Deferred";
import { downloadBlob } from "@/utils/download";
import { needsSaveAtom } from "../state";
import { useNotebookBeforeUnload } from "../useNotebookBeforeUnload";

vi.mock("@/utils/download", () => ({
  downloadBlob: vi.fn(),
  downloadByURL: vi.fn(),
}));
vi.mock("@/core/wasm/utils", () => ({ isWasm: vi.fn(() => true) }));
const wrapper = ({ children }: PropsWithChildren) => (
  <Provider store={store}>{children}</Provider>
);
const lifetimes: AbortController[] = [];
const C1 = cellId("c1");

function setup(needsSave = false, notebookId = "n1") {
  const host = createTestHost(document(notebookId));
  host.apply([
    { kind: "replace_cell", base_etag: "*", cell: { id: C1, code: "x = 1" } },
  ]);
  const confirmed = atom<Document | null>(host.document());
  const shown = atom<Document | null>(host.document());
  const backend = fakeBackend({
    edit: async (_id, changes) => {
      const { result, update } = host.apply(changes);
      if (update) {
        store.set(confirmed, update);
        store.set(shown, update);
      }
      return result;
    },
  });
  const backendAtom = atom<typeof backend | null>(backend);
  const model = createDocumentModel({
    store,
    documentAtom: confirmed,
    shownDocumentAtom: shown,
    backendAtom,
  });
  const lifetime = new AbortController();
  lifetimes.push(lifetime);
  model.start({ signal: lifetime.signal });
  store.set(activeDocumentModelAtom, model);
  store.set(
    activeNotebookReplicaAtom,
    partial<NotebookReplica>({ shownDocumentAtom: shown }, "replica"),
  );
  const hook = renderHook(
    ({ needsSave }) => useNotebookBeforeUnload(needsSave),
    { wrapper, initialProps: { needsSave } },
  );
  const edit = (code = "x = 2") =>
    act(() => store.set(model.editAtom, (tx) => tx.setCode(C1, code)));
  const flush = () =>
    act(async () => {
      await model.flush();
    });
  const source = (): ReadCodeResponse => ({
    contents: store.get(shown)!.cells.get(C1)!.code!,
    source: { notebookId, etag: store.get(shown)!.revision.etag },
  });
  return { ...hook, model, confirmed, shown, backendAtom, edit, flush, source };
}

async function exportSource(
  readCode: () => Promise<ReadCodeResponse>,
  download = vi.fn(),
  type: "source" | "flat" = "source",
) {
  await exportNotebook({
    format: "script",
    options: { ...DEFAULT_EXPORT_OPTIONS, script: { type } },
    requests: MockRequestClient.create({
      readCode: vi.fn(readCode),
      exportAsScript: vi.fn().mockResolvedValue({
        contents: "flat",
        filename: "flat.py",
        mediaType: "text/plain",
      }),
    }),
    sourceFilename: "notebook.py",
    htmlFiles: [],
    getLayout: vi.fn(),
    captureOutputs: vi.fn(),
    capturePNG: vi.fn(),
    downloadFile: download,
  });
}

function warnsBeforeUnload() {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(isWasm).mockReturnValue(true);
  store.set(initialModeAtom, "edit");
});
afterEach(() => {
  cleanup();
  lifetimes.splice(0).forEach((lifetime) => lifetime.abort());
  store.set(activeDocumentModelAtom, null);
  store.set(activeNotebookReplicaAtom, null);
  store.set(initialModeAtom, undefined);
  store.set(requestClientAtom, null);
});

describe("WASM export warning", () => {
  it("starts clean and warns for drafts and confirmed edits regardless of autosaving", async () => {
    const { edit, flush, rerender } = setup(true);
    expect(warnsBeforeUnload()).toBe(false);
    edit();
    expect(warnsBeforeUnload()).toBe(true);
    await flush();
    rerender({ needsSave: false });
    expect(warnsBeforeUnload()).toBe(true);
  });

  it("recognizes undo before submission and after synchronization", async () => {
    const { edit, flush } = setup();
    edit();
    edit("x = 1");
    expect(warnsBeforeUnload()).toBe(false);
    edit();
    await flush();
    edit("x = 1");
    await flush();
    expect(warnsBeforeUnload()).toBe(false);
  });

  it("checkpoints the serialized revision when edits race with export and undo", async () => {
    const { edit, flush, source } = setup();
    edit();
    const response = new Deferred<ReadCodeResponse>();
    const downloaded = vi.fn();
    const exporting = exportSource(() => response.promise, downloaded);
    edit("x = 3");
    await flush();
    response.resolve(source());
    await exporting;
    expect(downloaded).toHaveBeenCalledWith(
      expect.objectContaining({ contents: "x = 3" }),
    );
    expect(warnsBeforeUnload()).toBe(false);
    edit("x = 2");
    await flush();
    expect(warnsBeforeUnload()).toBe(true);
    edit("x = 3");
    await flush();
    expect(warnsBeforeUnload()).toBe(false);
  });

  it("keeps newer drafts dirty when a source response arrives", async () => {
    const { edit, flush, source } = setup();
    edit();
    await flush();
    const serialized = source();
    const response = new Deferred<ReadCodeResponse>();
    const exporting = exportSource(() => response.promise);
    edit("x = 3");
    response.resolve(serialized);
    await exporting;
    expect(warnsBeforeUnload()).toBe(true);
  });

  it.each(["fetch", "download"])(
    "keeps the checkpoint if %s fails",
    async (failure) => {
      const { edit, flush, source } = setup();
      edit();
      await flush();
      await expect(
        exportSource(
          async () => {
            if (failure === "fetch") {
              throw new Error("failed");
            }
            return source();
          },
          vi.fn(() => {
            throw new Error("failed");
          }),
        ),
      ).rejects.toThrow("failed");
      expect(warnsBeforeUnload()).toBe(true);
    },
  );

  it("ignores saving and confirmation metadata but warns for app configuration", () => {
    const { shown } = setup();
    const before = store.get(shown)!;
    act(() =>
      store.set(shown, {
        ...before,
        revision: {
          ...before.revision,
          saved_etag: before.revision.etag,
          version: 2,
        },
      }),
    );
    expect(warnsBeforeUnload()).toBe(false);
    act(() =>
      store.set(shown, {
        ...before,
        revision: {
          ...before.revision,
          app_config: { app_title: "Edited" },
          etag: "new-config",
        },
      }),
    );
    expect(warnsBeforeUnload()).toBe(true);
  });

  it("warns for cell settings, names, and order edits", () => {
    const { model } = setup();
    for (const change of [
      () => store.set(model.editAtom, (tx) => tx.setName(C1, "renamed")),
      () =>
        store.set(model.editAtom, (tx) =>
          tx.updateConfig(C1, { disabled: true }),
        ),
      () => store.set(model.editAtom, (tx) => tx.setOrder([cellId("c2"), C1])),
    ]) {
      act(change);
      expect(warnsBeforeUnload()).toBe(true);
    }
  });

  it.each([false, true])(
    "preserves dirty=%s through a temporary disconnection",
    (dirty) => {
      const { edit, confirmed, shown, backendAtom } = setup();
      if (dirty) {
        edit();
      }
      act(() => {
        store.set(confirmed, null);
        store.set(shown, null);
        store.set(backendAtom, null);
      });
      expect(warnsBeforeUnload()).toBe(dirty);
    },
  );

  it("counts disconnected drafts and undo for both saving and exporting", () => {
    const { edit, confirmed, shown, backendAtom } = setup();
    const before = store.get(shown)!;
    act(() => {
      store.set(shown, {
        ...before,
        revision: { ...before.revision, saved_etag: before.revision.etag },
      });
      store.set(confirmed, null);
      store.set(backendAtom, null);
    });
    edit();
    expect(store.get(needsSaveAtom)).toBe(true);
    expect(warnsBeforeUnload()).toBe(true);
    edit("x = 1");
    expect(store.get(needsSaveAtom)).toBe(false);
    expect(warnsBeforeUnload()).toBe(false);
  });

  it("starts a new checkpoint for a new session and ignores an old response", async () => {
    const first = setup();
    first.edit();
    await first.flush();
    const response = new Deferred<ReadCodeResponse>();
    const exporting = exportSource(() => response.promise);
    first.unmount();
    const second = setup(false, "n2");
    expect(warnsBeforeUnload()).toBe(false);
    second.edit();
    response.resolve(first.source());
    await exporting;
    expect(warnsBeforeUnload()).toBe(true);
  });

  it.each(["source", "flat"] as const)(
    "only checkpoints source exports (%s)",
    async (type) => {
      const { edit, flush, source } = setup();
      edit();
      await flush();
      await exportSource(async () => source(), vi.fn(), type);
      expect(warnsBeforeUnload()).toBe(type !== "source");
    },
  );

  it.each([true, false])(
    "uses Python's file identity for workspace downloads (source=%s)",
    async (active) => {
      const { edit, flush, source } = setup();
      edit();
      await flush();
      store.set(
        requestClientAtom,
        MockRequestClient.create({
          sendFileDetails: vi.fn().mockResolvedValue({
            ...source(),
            source: active ? source().source : null,
          }),
        }),
      );
      await downloadFile("/marimo/./notebook.py", "download.py");
      expect(downloadBlob).toHaveBeenCalledOnce();
      expect(warnsBeforeUnload()).toBe(!active);
    },
  );

  it("does not warn in read-only WASM mode", () => {
    store.set(initialModeAtom, "read");
    const { edit } = setup(true);
    edit();
    expect(warnsBeforeUnload()).toBe(false);
  });

  it("preserves server save-based warnings", () => {
    vi.mocked(isWasm).mockReturnValue(false);
    const { edit, rerender } = setup();
    edit();
    expect(warnsBeforeUnload()).toBe(false);
    rerender({ needsSave: true });
    expect(warnsBeforeUnload()).toBe(true);
  });

  it("removes the listener when unmounted", () => {
    const { edit, unmount } = setup();
    edit();
    unmount();
    expect(warnsBeforeUnload()).toBe(false);
  });
});
