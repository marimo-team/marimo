/* Copyright 2026 Marimo. All rights reserved. */

import { act, render, renderHook } from "@testing-library/react";
import { Provider } from "jotai";
import type { PropsWithChildren } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { MockNotebook } from "@/__mocks__/notebook";
import { partial } from "@/__mocks__/partial";
import { Deferred } from "@/utils/Deferred";
import { PyodideBridge } from "@/core/wasm/bridge";
import { MockRequestClient } from "@/__mocks__/requests";
import { notebookAtom } from "@/core/cells/cells";
import { CellId } from "@/core/cells/ids";
import { initialLayoutState, layoutStateAtom } from "@/core/layout/state";
import { connectionAtom } from "@/core/network/connection";
import { requestClientAtom } from "@/core/network/requests";
import { document } from "@/core/notebook/document/__tests__/fixtures";
import { ConnectionState } from "@/core/session/types";
import { store } from "@/core/state/jotai";
import { useNotebookDocumentSave } from "../document";
import type { WasmEditor } from "@/core/wasm/host";
import { wasmHostAtom, workspaceVersionAtom } from "@/core/wasm/state";
import { NotebookPersistence, useSaveNotebook } from "../save-component";
import { needsSaveAtom, savedLayoutAtom } from "../state";

vi.mock("../document", () => ({ useNotebookDocumentSave: vi.fn() }));

afterEach(() => {
  vi.restoreAllMocks();
  store.set(wasmHostAtom, undefined);
  store.set(workspaceVersionAtom, 0);
});

function setup() {
  const replica = MockExecutions.seed(store, [], null, document());
  const save = vi.fn<() => Promise<void>>().mockResolvedValue(undefined);
  vi.mocked(useNotebookDocumentSave).mockReturnValue(save);
  store.set(replica.notebookAtom, {
    ...MockExecutions.notebook(),
    operations: ["notebook.edit", "notebook.save"],
  });
  store.set(
    notebookAtom,
    MockNotebook.notebookState({ cellData: { [CellId.create()]: {} } }),
  );
  store.set(connectionAtom, { state: ConnectionState.OPEN });
  const requests = MockRequestClient.create();
  store.set(requestClientAtom, requests);
  store.set(layoutStateAtom, initialLayoutState());
  store.set(savedLayoutAtom, undefined);
  const wrapper = ({ children }: PropsWithChildren) => (
    <Provider store={store}>{children}</Provider>
  );
  const { result } = renderHook(useSaveNotebook, { wrapper });
  return {
    wrapper,
    saveNotebook: result.current.saveNotebook,
    save,
    saveLayout: requests.saveLayout,
  };
}

it("saves cells without a layout endpoint for the default layout", async () => {
  const { saveNotebook, save, saveLayout } = setup();
  await saveNotebook(false);
  expect(save).toHaveBeenCalled();
  expect(saveLayout).not.toHaveBeenCalled();
});

it("saves cells after a layout failure and retries clearing the sidecar", async () => {
  const { saveNotebook, save, saveLayout } = setup();
  store.set(savedLayoutAtom, { selectedLayout: "grid", layoutData: {} });
  saveLayout.mockRejectedValueOnce(new Error("layout unavailable"));
  await saveNotebook(false);
  expect(save).toHaveBeenCalled();
  expect(store.get(needsSaveAtom)).toBe(true);
  await saveNotebook(false);
  expect(saveLayout).toHaveBeenNthCalledWith(2, { layout: null });
  expect(store.get(needsSaveAtom)).toBe(false);
});

function setupHost() {
  const { wrapper, save } = setup();
  const disconnect = vi.fn();
  const connect = vi.fn((_editor: WasmEditor) => disconnect);
  const onDirtyChange = vi.fn();
  store.set(wasmHostAtom, { persist: vi.fn(), connect, onDirtyChange });
  const { unmount } = render(<NotebookPersistence />, { wrapper });
  const [[editor]] = connect.mock.calls;
  return { editor, save, connect, disconnect, onDirtyChange, unmount };
}

it("keeps the host dirty until flush succeeds and disconnects on unmount", async () => {
  const { editor, save, connect, disconnect, onDirtyChange, unmount } =
    setupHost();
  expect(onDirtyChange).toHaveBeenLastCalledWith(false);
  act(() => store.set(workspaceVersionAtom, 1));
  expect(onDirtyChange).toHaveBeenLastCalledWith(true);
  save.mockRejectedValueOnce(new Error("conflict"));
  await act(async () => {
    await expect(editor.flush()).rejects.toThrow("not been saved");
  });
  expect(onDirtyChange).toHaveBeenLastCalledWith(true);
  save.mockImplementationOnce(async () => store.set(workspaceVersionAtom, 0));
  await act(() => editor.flush());
  expect(onDirtyChange).toHaveBeenLastCalledWith(false);
  expect(connect).toHaveBeenCalledOnce();
  unmount();
  expect(disconnect).toHaveBeenCalledOnce();
  store.set(workspaceVersionAtom, 1);
  expect(onDirtyChange).toHaveBeenCalledTimes(3);
});

it("takes a recovery snapshot while a save is pending", async () => {
  const { editor, save, unmount } = setupHost();
  const pending = new Deferred<void>();
  const started = new Deferred<void>();
  save.mockImplementationOnce(() => {
    started.resolve();
    return pending.promise;
  });
  const snapshot = vi.fn<PyodideBridge["snapshot"]>().mockResolvedValue({
    filename: "notebook.py",
    contents: "x = 1",
  });
  vi.spyOn(PyodideBridge, "INSTANCE", "get").mockReturnValue(
    partial<PyodideBridge>({ snapshot }),
  );

  const saving = editor.flush();
  try {
    await started.promise;
    const recovery = editor.snapshot();
    expect(snapshot).toHaveBeenCalledExactlyOnceWith(null);
    await expect(recovery).resolves.toMatchObject({ contents: "x = 1" });
  } finally {
    pending.resolve();
    await saving;
    unmount();
  }
});
