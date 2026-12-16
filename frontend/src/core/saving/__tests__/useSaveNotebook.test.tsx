/* Copyright 2026 Marimo. All rights reserved. */

import { renderHook } from "@testing-library/react";
import { Provider } from "jotai";
import type { PropsWithChildren } from "react";
import { expect, it, onTestFinished, vi } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { MockNotebook } from "@/__mocks__/notebook";
import { MockRequestClient } from "@/__mocks__/requests";
import { notebookAtom } from "@/core/cells/cells";
import { CellId } from "@/core/cells/ids";
import { configOverridesAtom } from "@/core/config/config";
import { initialLayoutState, layoutStateAtom } from "@/core/layout/state";
import { connectionAtom } from "@/core/network/connection";
import { requestClientAtom } from "@/core/network/requests";
import { document } from "@/core/notebook/document/__tests__/fixtures";
import { fakeBackend } from "@/core/notebook/replica/__tests__/fixtures";
import { ConnectionState } from "@/core/session/types";
import { store } from "@/core/state/jotai";
import { useNotebookDocumentSave } from "../document";
import { useSaveNotebook } from "../save-component";
import { needsSaveAtom, savedLayoutAtom } from "../state";

vi.mock("../document", () => ({ useNotebookDocumentSave: vi.fn() }));

function setup(backend = fakeBackend()) {
  const replica = MockExecutions.seed(store, [], null, document());
  store.set(replica.backendAtom, backend);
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
    replica,
    format: requests.sendFormat,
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

async function earlySave() {
  const { replica, saveNotebook, format, saveLayout, save } = setup(
    fakeBackend({ expectsRuntime: true }),
  );
  const overrides = store.get(configOverridesAtom);
  store.set(configOverridesAtom, { save: { format_on_save: true } });
  onTestFinished(() => store.set(configOverridesAtom, overrides));
  store.set(savedLayoutAtom, { selectedLayout: "grid", layoutData: {} });

  const pending = saveNotebook(true);
  await Promise.resolve();
  expect(format).not.toHaveBeenCalled();
  expect(saveLayout).not.toHaveBeenCalled();
  expect(save).not.toHaveBeenCalled();
  return { replica, pending, format, saveLayout, save };
}

it("waits to format and write the layout until the session attaches", async () => {
  const { replica, format, saveLayout, save, pending } = await earlySave();
  store.set(
    replica.runtimeAtom,
    MockExecutions.runtime({ status: "starting", message: null }),
  );
  await pending;
  expect(format).toHaveBeenCalledOnce();
  expect(format).toHaveBeenCalledBefore(saveLayout);
  expect(saveLayout).toHaveBeenCalledBefore(save);
  expect(save).toHaveBeenCalledOnce();
});

it.each(["stream reset", "lost edit permission"])(
  "cancels the save and releases the queue after %s",
  async (reason) => {
    const { replica, pending, format, saveLayout, save } = await earlySave();
    if (reason === "stream reset") {
      store.set(replica.generationAtom, (n) => n + 1);
    } else {
      store.set(replica.notebookAtom, {
        ...MockExecutions.notebook(),
        operations: [],
      });
    }
    store.set(replica.runtimeAtom, MockExecutions.runtime());
    await pending;
    expect(format).not.toHaveBeenCalled();
    expect(saveLayout).not.toHaveBeenCalled();
    expect(save).not.toHaveBeenCalled();
    const next = setup();
    await next.saveNotebook(false);
    expect(next.save).toHaveBeenCalledOnce();
  },
);
