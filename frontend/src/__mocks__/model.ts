/* Copyright 2026 Marimo. All rights reserved. */

import { NotebookClient } from "@marimo-team/client";
import type { Model, ModelWriteResponse } from "@marimo-team/client/protocol";
import { createStore } from "jotai/vanilla";
import { vi } from "vitest";
import { activeModelDraftsAtom, createModelDrafts } from "@/core/notebook";
import { createReplicaFrame } from "@/core/notebook/replica";
import { activeNotebookFrameAtom } from "@/core/session/active-notebook";
import { Deferred } from "@/utils/Deferred";
import { MockExecutions } from "./executions";

export function acceptedWrite(
  state: Model["state"],
  patched = true,
  version = patched ? 2 : 1,
) {
  return {
    status: 200,
    body: { state, patched, version } satisfies ModelWriteResponse,
  };
}

/** Hold the first response so tests can deliver stream updates in either order. */
export function mockModel(
  model: Model,
  {
    store = createStore(),
    delayedFrame = false,
  }: { store?: ReturnType<typeof createStore>; delayedFrame?: boolean } = {},
) {
  const replica = MockExecutions.seed(store, []);
  const lifetime = new AbortController();
  let version = model.version ?? 1;
  store.set(replica.modelsAtom, new Map([[model.id, { ...model, version }]]));
  const frame = delayedFrame
    ? createReplicaFrame(store, replica, { signal: lifetime.signal })
    : replica;
  store.set(activeNotebookFrameAtom, frame);
  const session = createModelDrafts({
    store,
    replica,
    frame,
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

  function publish(state: Model["state"]) {
    version++;
    store.set(
      replica.modelsAtom,
      new Map([[model.id, { ...model, state, version }]]),
    );
  }

  return {
    id: model.id,
    replica,
    session,
    frame,
    stop: () => {
      lifetime.abort();
      store.set(activeModelDraftsAtom, null);
    },
    store,
    send,
    reply,
    publish,
    reset: () => store.set(replica.modelsAtom, new Map()),
    connected: (ready: boolean) =>
      store.set(replica.notebookAtom, ready ? notebook : null),
  };
}
