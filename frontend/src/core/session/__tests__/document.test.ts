/* Copyright 2026 Marimo. All rights reserved. */

import type * as Protocol from "@marimo-team/client/protocol";
import { createStore } from "jotai";
import { expect, it, onTestFinished, vi } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { cellId } from "@/__tests__/branded";
import { waitForRuntime } from "@/core/executions/atoms";
import { createDocumentModel } from "@/core/notebook/document";
import {
  cell,
  document,
  withCells,
} from "@/core/notebook/document/__tests__/fixtures";
import {
  type FakeEdit,
  fakeBackend,
} from "@/core/notebook/replica/__tests__/fixtures";
import { ConnectionState, WebSocketClosedReason } from "../types";

function setup(initialCode = "local") {
  const store = createStore();
  const replica = MockExecutions.seed(store, [], null, document());
  const edit = vi.fn<FakeEdit>(async () => {
    const confirmed = withCells(document(), { c1: cell("c1", "local") });
    store.set(replica.documentAtom, confirmed);
    return {
      ok: true,
      status: 200,
      data: { document: confirmed.revision, cells: {} },
    };
  });
  store.set(replica.backendAtom, fakeBackend({ edit }));
  store.set(replica.sessionAttachedAtom, false);
  const model = createDocumentModel({
    store,
    documentAtom: replica.documentAtom,
    shownDocumentAtom: replica.shownDocumentAtom,
    backendAtom: replica.backendAtom,
    session: {
      attached: replica.sessionAttachedAtom,
      wait: (signal) => waitForRuntime(store, "attached", signal),
    },
  });
  const controller = new AbortController();
  onTestFinished(() => controller.abort());
  model.start({ signal: controller.signal });
  store.set(model.editAtom, (tx) => tx.setCode(cellId("c1"), initialCode));
  return { store, replica, model, edit, controller };
}

it.each<Protocol.RuntimeState>([
  { status: "starting", message: null },
  { status: "ready" },
  { status: "stopping" },
  {
    status: "ended",
    ended_at: "2026-10-01T09:30:00Z",
    outcome: { kind: "stopped" },
  },
])(
  "holds edits until the session attaches even if the runtime is $status",
  async (state) => {
    const { store, replica, model, edit } = setup();
    store.set(replica.runtimeAtom, MockExecutions.runtime(state));
    const saving = model.flush();
    await Promise.resolve();
    expect(edit).not.toHaveBeenCalled();
    store.set(replica.sessionAttachedAtom, true);
    await saving;
    expect(edit).toHaveBeenCalledOnce();
    expect(store.get(model.documentAtom)?.cells.get(cellId("c1"))?.code).toBe(
      "local",
    );
  },
);

it("cancels a save before attachment when the editor closes", async () => {
  const { store, replica, model, edit, controller } = setup();
  const saving = model.flush();
  await Promise.resolve();
  controller.abort();
  await expect(saving).rejects.toBe(controller.signal.reason);
  store.set(replica.sessionAttachedAtom, true);
  expect(edit).not.toHaveBeenCalled();
});

it("keeps a permission denial after attachment without resubmitting", async () => {
  const { store, replica, model, edit } = setup();
  edit.mockResolvedValueOnce({
    ok: false,
    status: 403,
    problem: {
      type: "urn:marimo:problem:forbidden",
      title: "Forbidden",
      status: 403,
    },
  });
  const saving = model.flush();
  await Promise.resolve();
  expect(edit).not.toHaveBeenCalled();
  store.set(replica.sessionAttachedAtom, true);
  await expect(saving).rejects.toThrow("Forbidden");
  store.set(replica.sessionAttachedAtom, false);
  store.set(replica.sessionAttachedAtom, true);
  await expect(model.flush()).rejects.toThrow("Forbidden");
  expect(edit).toHaveBeenCalledOnce();
});

it("flushes the latest draft after reconnect without an explicit retry", async () => {
  const { store, replica, model, edit } = setup("partial");
  const saving = model.flush();
  store.set(replica.notebookAtom, null);
  store.set(replica.connectionAtom, {
    state: ConnectionState.CLOSED,
    code: WebSocketClosedReason.KERNEL_DISCONNECTED,
    reason: "disconnected",
  });
  await expect(saving).rejects.toThrow("disconnected");
  expect(edit).not.toHaveBeenCalled();
  expect(store.get(model.documentAtom)?.cells.get(cellId("c1"))?.code).toBe(
    "partial",
  );

  store.set(replica.connectionAtom, { state: ConnectionState.OPEN });
  store.set(replica.notebookAtom, MockExecutions.notebook());
  store.set(replica.sessionAttachedAtom, true);
  store.set(model.editAtom, (tx) => tx.setCode(cellId("c1"), "local"));
  await model.flush();
  expect(edit).toHaveBeenCalledOnce();
  expect(edit.mock.calls[0][1]).toMatchObject([{ cell: { code: "local" } }]);
});

it("resumes an unsent draft automatically after a dropped connection", async () => {
  vi.useFakeTimers();
  onTestFinished(() => {
    vi.useRealTimers();
  });
  const { store, replica, model, edit } = setup();
  const saving = model.flush();
  await Promise.resolve();
  store.set(replica.notebookAtom, null);
  await expect(saving).rejects.toThrow("disconnected");
  await vi.advanceTimersByTimeAsync(1000);
  expect(edit).not.toHaveBeenCalled();
  expect(store.get(model.syncStatusAtom).status).toBe("pending");
  store.set(replica.notebookAtom, MockExecutions.notebook());
  store.set(replica.sessionAttachedAtom, true);
  await vi.advanceTimersToNextTimerAsync();
  expect(edit).toHaveBeenCalledOnce();
  await model.flush();
  expect(store.get(model.syncStatusAtom).status).toBe("idle");
});
