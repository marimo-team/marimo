/* Copyright 2026 Marimo. All rights reserved. */

import { NotebookClient } from "@marimo-team/client";
import type { Model, ModelWriteResponse } from "@marimo-team/client/protocol";
import { createStore } from "jotai/vanilla";
import { vi } from "vitest";
import { activeModelDraftsAtom, createModelDrafts } from "@/core/notebook";
import { Deferred } from "@/utils/Deferred";
import { MockExecutions } from "./executions";

export function acceptedWrite(state: Model["state"], patched = true) {
  return { status: 200, body: { state, patched } satisfies ModelWriteResponse };
}

/** Hold the first response so tests can deliver stream updates in either order. */
export function mockModel(model: Model, store = createStore()) {
  const replica = MockExecutions.seed(store, []);
  const lifetime = new AbortController();
  const session = createModelDrafts({
    store,
    replica,
    frame: replica,
    signal: lifetime.signal,
  });
  store.set(activeModelDraftsAtom, session);
  const send = vi.fn<Parameters<typeof NotebookClient.unstable_over>[0]>();
  const reply = new Deferred<unknown>();
  send.mockReturnValueOnce(reply.promise);
  store.set(replica.backendAtom, {
    notebook: (notebookId) =>
      NotebookClient.unstable_over(send, { notebookId }),
    transport: async () => undefined,
  });
  const notebook = {
    ...MockExecutions.notebook(),
    operations: ["model.write"],
  };
  store.set(replica.notebookAtom, notebook);

  function publish(state: Model["state"], requestId?: string) {
    store.set(
      replica.modelsAtom,
      new Map([[model.id, { ...model, state, requestId }]]),
    );
  }
  publish(model.state);

  return {
    id: model.id,
    replica,
    session,
    stop: () => {
      lifetime.abort();
      store.set(activeModelDraftsAtom, null);
    },
    store,
    send,
    reply,
    publish,
    publishWrite: (state: Model["state"]) =>
      publish(state, send.mock.lastCall?.[0].headers?.["idempotency-key"]),
    reset: () => store.set(replica.modelsAtom, new Map()),
    connected: (ready: boolean) =>
      store.set(replica.notebookAtom, ready ? notebook : null),
  };
}
