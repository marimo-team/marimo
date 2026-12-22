/* Copyright 2026 Marimo. All rights reserved. */

import * as Protocol from "@marimo-team/client/protocol";
import { act, cleanup, renderHook } from "@testing-library/react";
import { atom, Provider } from "jotai";
import type { PropsWithChildren } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { partial } from "@/__mocks__/partial";
import { MockRequestClient } from "@/__mocks__/requests";
import { downloadFile } from "@/components/editor/file-tree/download";
import { requestClientAtom } from "@/core/network/requests";
import { filenameAtom } from "@/core/saving/file-state";
import { exportNotebook } from "@/components/editor/actions/export-dialog/export-notebook";
import { DEFAULT_EXPORT_OPTIONS } from "@/components/editor/actions/export-dialog/state";
import { initialModeAtom } from "@/core/mode";
import type {
  DocumentModel,
  EditableCell,
  EditableDocument,
} from "@/core/notebook/document";
import type { Document, NotebookReplica } from "@/core/notebook/replica";
import {
  activeDocumentModelAtom,
  activeNotebookReplicaAtom,
} from "@/core/session/active-notebook";
import { store } from "@/core/state/jotai";
import { withNotebookSourceDownload } from "@/core/wasm/export-state";
import { isWasm } from "@/core/wasm/utils";
import { Deferred } from "@/utils/Deferred";
import { useNotebookBeforeUnload } from "../useNotebookBeforeUnload";

vi.mock("@/utils/download", () => ({
  downloadBlob: vi.fn(),
  downloadByURL: vi.fn(),
}));

vi.mock("@/core/wasm/utils", () => ({ isWasm: vi.fn(() => true) }));

const wrapper = ({ children }: PropsWithChildren) => (
  <Provider store={store}>{children}</Provider>
);

function editableCell(id: string, code = "x = 1"): EditableCell {
  return {
    id: Protocol.CellInput.parse({ id, code }).id,
    code,
    name: "_",
    config: Protocol.CellConfigInput.parse({}),
  };
}

function setup(needsSave = false) {
  const cell = editableCell("a");
  const document = atom<EditableDocument | null>({
    order: [cell.id],
    cells: new Map([[cell.id, cell]]),
  });
  const confirmed = atom<Document | null>({
    revision: {
      notebook_id: "nb",
      order: [cell.id],
      app_config: {},
      etag: "v1",
      saved_etag: null,
      order_etag: "o1",
      app_config_etag: "a1",
      version: 1,
    },
    cells: new Map(),
  });
  store.set(
    activeDocumentModelAtom,
    partial<DocumentModel>({ documentAtom: document }, "model"),
  );
  store.set(
    activeNotebookReplicaAtom,
    partial<NotebookReplica>({ shownDocumentAtom: confirmed }, "replica"),
  );
  const hook = renderHook(
    ({ needsSave }) => useNotebookBeforeUnload(needsSave),
    { wrapper, initialProps: { needsSave } },
  );
  const edit = (code = "x = 2") => {
    const cell = editableCell("a", code);
    act(() =>
      store.set(document, {
        order: [cell.id],
        cells: new Map([[cell.id, cell]]),
      }),
    );
  };
  return { ...hook, document, confirmed, edit };
}

function warnsBeforeUnload(): boolean {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
}

beforeEach(() => {
  vi.mocked(isWasm).mockReturnValue(true);
  store.set(initialModeAtom, "edit");
  store.set(filenameAtom, "notebook.py");
});

afterEach(() => {
  cleanup();
  store.set(activeDocumentModelAtom, null);
  store.set(activeNotebookReplicaAtom, null);
  store.set(initialModeAtom, undefined);
  store.set(filenameAtom, null);
  store.set(requestClientAtom, null);
});

describe("WASM export warning", () => {
  it("does not warn for the initially loaded notebook, even when never saved", () => {
    setup(true);
    expect(warnsBeforeUnload()).toBe(false);
  });

  it("warns for local edits independently of browser saving", () => {
    const { edit, rerender } = setup(true);
    edit();
    expect(warnsBeforeUnload()).toBe(true);
    rerender({ needsSave: false });
    expect(warnsBeforeUnload()).toBe(true);
  });

  it("stops warning when edits are undone", () => {
    const { edit } = setup();
    edit();
    expect(warnsBeforeUnload()).toBe(true);
    edit("x = 1");
    expect(warnsBeforeUnload()).toBe(false);
  });

  it("clears the warning after a successful source download and warns for subsequent edits", async () => {
    const { edit } = setup();
    edit();
    await withNotebookSourceDownload(async () => undefined);
    expect(warnsBeforeUnload()).toBe(false);
    edit("x = 3");
    expect(warnsBeforeUnload()).toBe(true);
  });

  it("keeps the warning when a download fails", async () => {
    const { edit } = setup();
    edit();
    await expect(
      withNotebookSourceDownload(async () => {
        throw new Error("download failed");
      }),
    ).rejects.toThrow("download failed");
    expect(warnsBeforeUnload()).toBe(true);
  });

  it("does not clear newer edits made while an export is in flight", async () => {
    const { edit } = setup();
    edit();
    const downloaded = new Deferred<void>();
    const exporting = withNotebookSourceDownload(() => downloaded.promise);
    edit("x = 3");
    downloaded.resolve();
    await exporting;
    expect(warnsBeforeUnload()).toBe(true);
    edit("x = 2");
    expect(warnsBeforeUnload()).toBe(false);
  });

  it("ignores changes to confirmation metadata", () => {
    const { document, confirmed } = setup();
    const cell = { ...editableCell("a"), etag: "new-etag", version: 2 };
    act(() => {
      store.set(document, {
        order: [cell.id],
        cells: new Map([[cell.id, cell]]),
      });
      store.set(
        confirmed,
        (value) =>
          value && {
            ...value,
            revision: {
              ...value.revision,
              etag: "v2",
              saved_etag: "v2",
              version: 2,
            },
          },
      );
    });
    expect(warnsBeforeUnload()).toBe(false);
  });

  it("warns about cell settings, names, and structural edits", () => {
    const { document } = setup();
    const cell = editableCell("a");
    for (const changed of [
      { ...cell, name: "renamed" },
      { ...cell, config: { ...cell.config, disabled: true } },
      editableCell("b"),
    ]) {
      act(() =>
        store.set(document, {
          order: [changed.id],
          cells: new Map([[changed.id, changed]]),
        }),
      );
      expect(warnsBeforeUnload()).toBe(true);
    }
  });

  it("warns about app settings changes", () => {
    const { confirmed } = setup();
    act(() =>
      store.set(
        confirmed,
        (value) =>
          value && {
            ...value,
            revision: {
              ...value.revision,
              app_config: { app_title: "Edited title" },
            },
          },
      ),
    );
    expect(warnsBeforeUnload()).toBe(true);
  });

  it("keeps the last known unsaved state if the document becomes unavailable", () => {
    const { edit, document } = setup();
    edit();
    act(() => store.set(document, null));
    expect(warnsBeforeUnload()).toBe(true);
  });

  it("initializes a fresh checkpoint for a different notebook", () => {
    const first = setup();
    first.edit();
    expect(warnsBeforeUnload()).toBe(true);
    first.unmount();
    const second = setup();
    expect(warnsBeforeUnload()).toBe(false);
    second.edit();
    expect(warnsBeforeUnload()).toBe(true);
  });

  it("does not let a delayed export mark a different notebook as exported", async () => {
    const first = setup();
    first.edit();
    const downloaded = new Deferred<void>();
    const exporting = withNotebookSourceDownload(() => downloaded.promise);
    first.unmount();
    const second = setup();
    second.edit();
    downloaded.resolve();
    await exporting;
    expect(warnsBeforeUnload()).toBe(true);
  });

  it("does not warn in read-only WASM mode", () => {
    store.set(initialModeAtom, "read");
    const { edit } = setup(true);
    edit();
    expect(warnsBeforeUnload()).toBe(false);
  });

  it("preserves server save-based warnings", async () => {
    vi.mocked(isWasm).mockReturnValue(false);
    const { edit, rerender } = setup(false);
    edit();
    expect(warnsBeforeUnload()).toBe(false);
    rerender({ needsSave: true });
    expect(warnsBeforeUnload()).toBe(true);
    await withNotebookSourceDownload(async () => undefined);
    expect(warnsBeforeUnload()).toBe(true);
    rerender({ needsSave: false });
    expect(warnsBeforeUnload()).toBe(false);
  });

  it.each(["source", "flat"] as const)(
    "tracks the %s Python export action",
    async (type) => {
      const { edit } = setup();
      edit();
      const requests = MockRequestClient.create({
        readCode: vi.fn().mockResolvedValue({ contents: "x = 2" }),
        exportAsScript: vi.fn().mockResolvedValue({
          contents: "x = 2",
          filename: "notebook.script.py",
          mediaType: "text/plain",
        }),
      });
      await exportNotebook({
        format: "script",
        options: { ...DEFAULT_EXPORT_OPTIONS, script: { type } },
        requests,
        sourceFilename: "notebook.py",
        htmlFiles: [],
        getLayout: vi.fn(),
        captureOutputs: vi.fn(),
        capturePNG: vi.fn(),
        downloadFile: vi.fn(),
      });
      expect(warnsBeforeUnload()).toBe(type !== "source");
    },
  );

  it.each([
    ["/marimo/notebook.py", false],
    ["/marimo/other.py", true],
    ["/marimo/other/notebook.py", true],
  ] as const)("tracks workspace download %s", async (path, shouldWarn) => {
    const { edit } = setup();
    edit();
    store.set(
      requestClientAtom,
      MockRequestClient.create({
        sendFileDetails: vi.fn().mockResolvedValue({
          contents: "x = 2",
          mimeType: "text/plain",
          isBase64: false,
        }),
      }),
    );
    await downloadFile(path, "download.py");
    expect(warnsBeforeUnload()).toBe(shouldWarn);
  });

  it("removes its warning listener when unmounted", () => {
    const { edit, unmount } = setup();
    edit();
    expect(warnsBeforeUnload()).toBe(true);
    unmount();
    expect(warnsBeforeUnload()).toBe(false);
  });
});
