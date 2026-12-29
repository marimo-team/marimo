/* Copyright 2026 Marimo. All rights reserved. */
// @vitest-environment jsdom

import { NotebookClient, StreamStopped } from "@marimo-team/client";
import type { Model } from "@marimo-team/client/protocol";
import { createStore } from "jotai/vanilla";
import { expect, it, onTestFinished, vi } from "vitest";
import { acceptedWrite } from "@/__mocks__/model";
import { createNotebookReplica } from "@/core/notebook/replica";
import { ConnectionState } from "@/core/session/types";
import { Deferred } from "@/utils/Deferred";
import { Logger } from "@/utils/Logger";
import { followAnyWidgets } from "../host-transport";
import { WidgetRegistry } from "../registry";
import type { WidgetModelId } from "../types";

const id = "counter" as WidgetModelId;
const counter = {
  id,
  version: 1,
  contract: "anywidget.v1",
  config: { esm_spec: null },
  state: { count: 4 },
};

async function setup(operations = ["model.write", "model.send"]) {
  const store = createStore();
  const replica = createNotebookReplica(store);
  const registry = new WidgetRegistry();
  const lifetime = new AbortController();
  const session = followAnyWidgets({
    store,
    replica,
    registry,
    signal: lifetime.signal,
  });
  const send = vi.fn<Parameters<typeof NotebookClient.unstable_over>[0]>();
  interface Connection {
    receive: (message: unknown) => void;
    stop: () => void;
    cursor: string | null;
  }
  let opened = new Deferred<Connection>();
  const disconnect = replica.connect(
    {
      notebook: (notebookId) =>
        NotebookClient.unstable_over(send, { notebookId }),
      transport: ({ cursor, signal }, handlers) =>
        new Promise((resolve, reject) => {
          signal.addEventListener("abort", () => resolve(), { once: true });
          handlers.open();
          opened.resolve({
            receive: handlers.message,
            stop: () => reject(new StreamStopped("stopped")),
            cursor,
          });
        }),
    },
    { onNotification: vi.fn(), onModelEvent: session.onModelEvent },
  );
  onTestFinished(() => {
    lifetime.abort();
    disconnect();
  });
  let connection = await opened.promise;
  async function reconnect(reason: "malformed" | "stopped") {
    opened = new Deferred<Connection>();
    if (reason === "malformed") {
      connection.receive("{broken");
    } else {
      connection.stop();
    }
    await vi.waitFor(() =>
      expect(store.get(replica.connectionAtom).state).toBe(
        ConnectionState.CLOSED,
      ),
    );
    await replica.reconnect();
    connection = await opened.promise;
    return connection.cursor;
  }
  let seq = 0;
  function emit(event: string, data: object = {}) {
    connection.receive({
      event,
      id: String(++seq),
      data: { time: "2026-12-01T00:00:00Z", ...data },
    });
  }
  function snapshot(models: Model[] = [counter]) {
    emit("notebook", {
      notebook: {
        id: "nb",
        project_id: "p",
        name: "n",
        path: null,
        modified_at: null,
        operations,
      },
    });
    for (const model of models) {
      emit("model", { model });
    }
    emit("ready");
  }
  snapshot();
  return {
    registry,
    send,
    session,
    emit,
    snapshot,
    reconnect,
    records: () => store.get(replica.modelsAtom),
  };
}

it("leaves comm notifications active without host messaging", async () => {
  const { session, registry } = await setup(["model.write"]);
  expect(session.active()).toBe(false);
  expect(registry.getModelSync(id)).toBeUndefined();
});

it("detaches a mounted widget when its ID gets a different contract", async () => {
  const { registry, send, emit } = await setup();
  const model = await registry.getModel(id);
  const listener = vi.fn();
  model.on("msg:custom", listener);
  emit("model", { model: { ...counter, contract: "other.v1" } });
  emit("model.posted", { message: { id, content: "other" } });
  model.set("count", 5);
  model.save_changes();
  await model.send("draw");
  expect(send).not.toHaveBeenCalled();
  expect(listener).not.toHaveBeenCalled();
  expect(registry.getModelSync(id)).toBeUndefined();
});

it("reconnects healthy widgets after a malformed record", async () => {
  const { registry, send, emit, snapshot } = await setup();
  const other = { ...counter, id: "other" as WidgetModelId };
  const log = vi.spyOn(Logger, "error").mockImplementation(() => undefined);
  onTestFinished(() => log.mockRestore());
  emit("model", { model: other });
  const model = await registry.getModel(id);
  emit("reset");
  snapshot([{ ...other, config: {} }, counter]);
  expect(registry.getModelSync(other.id)).toBeUndefined();
  expect(registry.getModelSync(id)).toBe(model);
  send.mockResolvedValueOnce(acceptedWrite({ count: 4 }, false));
  model.set("count", 5);
  model.save_changes();
  await vi.waitFor(() => expect(model.get("count")).toBe(4));
  expect(send).toHaveBeenCalledOnce();
});

it("restores confirmed values after a rejected save and releases the message queue", async () => {
  const { registry, send } = await setup();
  const model = await registry.getModel(id);
  const log = vi.spyOn(Logger, "error").mockImplementation(() => undefined);
  onTestFinished(() => log.mockRestore());
  send
    .mockResolvedValueOnce({
      status: 400,
      body: {
        type: "urn:marimo:problem:invalid-request",
        status: 400,
        title: "Invalid request",
        detail: "Invalid count",
      },
    })
    .mockResolvedValueOnce({ status: 202, body: null });
  model.set("count", "invalid");
  model.save_changes();
  await model.send("read");
  expect(model.get("count")).toBe(4);
  expect(log).toHaveBeenCalledWith(
    "[anywidget] Failed to save model changes",
    expect.objectContaining({ message: "Invalid count" }),
  );
  expect(send).toHaveBeenCalledTimes(2);
});

it("keeps view-only fields local even in a save with synchronized traits", async () => {
  const { registry, send } = await setup();
  const model = await registry.getModel(id);
  send
    .mockResolvedValueOnce(acceptedWrite({ count: 4 }, false))
    .mockResolvedValueOnce({ status: 202, body: null });
  model.set("local", true);
  model.save_changes();
  model.set("local", false);
  model.set("count", 4);
  model.save_changes();
  await model.send("draw");
  expect(send.mock.calls.map(([call]) => call.body)).toEqual([
    { state: { count: 4 } },
    { content: "draw", buffers: [] },
  ]);
  expect(model.get("local")).toBe(false);
});

it("serializes saves and sends, captures payloads and protects a later local edit", async () => {
  const { registry, send, emit } = await setup();
  const model = await registry.getModel(id);
  const reply = new Deferred<unknown>();
  send
    .mockReturnValueOnce(reply.promise)
    .mockResolvedValueOnce({ status: 202, body: null })
    .mockResolvedValueOnce(acceptedWrite({ count: 10 }, true, 3));
  model.set("count", 5);
  model.save_changes();
  const payload = { draw: [1] };
  const pixels = Uint8Array.of(0, 1, 2, 3, 0);
  const sent = model.send(payload, undefined, [pixels.subarray(1, 4)]);
  payload.draw.push(2);
  pixels.fill(0);
  model.set("count", 15);
  await vi.waitFor(() => expect(send).toHaveBeenCalledOnce());
  emit("model.patched", {
    request_id: send.mock.calls[0][0].headers?.["idempotency-key"],
    patch: { id, version: 2, state: { count: 5 } },
  });
  expect(model.get("count")).toBe(15);
  model.save_changes();
  reply.resolve(acceptedWrite({ count: 5 }));
  await sent;
  await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(3));
  expect(send.mock.calls.map(([call]) => [call.operation, call.body])).toEqual([
    ["model.write", { state: { count: 5 } }],
    ["model.send", { content: { draw: [1] }, buffers: ["AQID"] }],
    ["model.write", { state: { count: 15 } }],
  ]);
  emit("model.patched", {
    request_id: send.mock.calls[2][0].headers?.["idempotency-key"],
    patch: { id, version: 3, state: { count: 10 } },
  });
  await vi.waitFor(() => expect(model.get("count")).toBe(10));
});

it("decodes child traits without mutating the replica and sends bytes once", async () => {
  const { registry, send, emit, records } = await setup();
  const childId = "child" as WidgetModelId;
  const waiting = registry.getModel(childId);
  const state = { buffers: "test", layer: { data: [null] }, nested: [] };
  emit("model", {
    model: {
      ...counter,
      id: childId,
      state,
      buffers: ["AQID", "BAUG"],
      buffer_paths: [["layer", "data", 0], ["pixels"]],
    },
  });
  const child = await waiting;
  const bytes = child.get("layer").data[0];
  expect(bytes).toBeInstanceOf(DataView);
  expect(records().get(childId)?.state).toEqual(state);
  send.mockResolvedValueOnce({
    status: 200,
    body: { version: 2, patched: true, state: {} },
  });
  child.set("pixels", bytes);
  child.set("nested", [bytes]);
  child.save_changes();
  await vi.waitFor(() => expect(send).toHaveBeenCalledOnce());
  expect(send.mock.calls[0][0].body).toEqual({
    state: { nested: [null] },
    buffers: ["AQID", "AQID"],
    buffer_paths: [["pixels"], ["nested", 0]],
  });
  emit("model.removed", { id: childId });
  expect(registry.getModelSync(childId)).toBeUndefined();
  expect(registry.getModelSync(id)).toBeDefined();
});

it("keeps a mounted model on reset, aborts queued work and delivers live messages once", async () => {
  const { registry, send, emit, snapshot } = await setup();
  const model = await registry.getModel(id);
  const listener = vi.fn();
  model.on("msg:custom", listener);
  const reply = new Deferred<unknown>();
  send.mockReturnValueOnce(reply.promise);
  model.set("count", 5);
  model.save_changes();
  const queued = model.send("queued");
  await vi.waitFor(() => expect(send).toHaveBeenCalledOnce());
  emit("reset");
  snapshot();
  reply.resolve(acceptedWrite({ count: 5 }));
  await queued;
  expect(send).toHaveBeenCalledOnce();
  expect(registry.getModelSync(id)).toBe(model);
  expect(model.get("count")).toBe(4);
  emit("model.posted", { message: { id, content: "ok", buffers: ["AQID"] } });
  expect(listener.mock.calls).toEqual([
    ["ok", [new DataView(Uint8Array.of(1, 2, 3).buffer)]],
  ]);
});

it("does not echo submitted objects or sliced views when the stream follows the reply", async () => {
  const { registry, send, emit } = await setup();
  const model = await registry.getModel(id);
  emit("model.patched", { patch: { id, version: 2, state: { layer: null } } });
  const wire = {
    version: 3,
    state: { layer: { name: "roads" } },
    buffer_paths: [["layer", "pixels"]],
    buffers: ["AQID"],
  };
  send
    .mockResolvedValueOnce({ status: 200, body: { ...wire, patched: true } })
    .mockResolvedValueOnce({ status: 200, body: { ...wire, patched: false } })
    .mockResolvedValueOnce({ status: 202, body: null });
  const view = new DataView(Uint8Array.of(4, 1, 2, 3, 4).buffer, 1, 3);
  const layer = { name: "roads", pixels: view };
  model.set("layer", layer);
  model.save_changes();
  const changed = vi.fn();
  model.on("change:layer", changed);
  await vi.waitFor(() => expect(send).toHaveBeenCalledOnce());
  emit("model.patched", {
    request_id: send.mock.calls[0][0].headers?.["idempotency-key"],
    patch: { id, ...wire },
  });
  expect(changed).not.toHaveBeenCalled();
  model.set("layer", layer);
  model.save_changes();
  changed.mockClear();
  await model.send("draw");
  expect(changed).not.toHaveBeenCalled();
  expect(model.get("layer")).toBe(layer);
});

it("orders a no-op after a delayed patch, and applies genuine Python changes to an unsaved field", async () => {
  const { registry, send, emit } = await setup();
  const model = await registry.getModel(id);
  send
    .mockResolvedValueOnce(acceptedWrite({ count: 5 }))
    .mockResolvedValueOnce(acceptedWrite({ count: 5 }, false, 2))
    .mockResolvedValueOnce({ status: 202, body: null });
  model.set("count", 5);
  model.save_changes();
  model.set("count", 5);
  model.save_changes();
  const done = model.send("draw");
  await vi.waitFor(() => expect(send).toHaveBeenCalledOnce());
  expect(model.get("count")).toBe(5);
  emit("model.patched", {
    request_id: send.mock.calls[0][0].headers?.["idempotency-key"],
    patch: { id, version: 2, state: { count: 5 } },
  });
  await done;
  expect(model.get("count")).toBe(5);
  model.set("count", 6);
  emit("model.patched", { patch: { id, version: 3, state: { count: 7 } } });
  model.save_changes();
  expect(model.get("count")).toBe(7);
  expect(send).toHaveBeenCalledTimes(3);
});

it("waits for a peer's no-op confirmation without restoring an older trait", async () => {
  const { registry, send, emit } = await setup();
  const model = await registry.getModel(id);
  send
    .mockResolvedValueOnce(acceptedWrite({ count: 5 }, false, 2))
    .mockResolvedValueOnce({ status: 202, body: null });
  model.set("count", 5);
  const change = vi.fn();
  model.on("change:count", change);
  model.save_changes();
  const done = model.send("read");
  await vi.waitFor(() => expect(send).toHaveBeenCalled());
  expect(model.get("count")).toBe(5);
  expect(send).toHaveBeenCalledOnce();
  emit("model.patched", { patch: { id, version: 2, state: { count: 5 } } });
  await done;
  expect(model.get("count")).toBe(5);
  expect(change).not.toHaveBeenCalled();
});

it("uses the latest trait when a peer has already overtaken a no-op", async () => {
  const { registry, send, emit } = await setup();
  const model = await registry.getModel(id);
  const reply = new Deferred<unknown>();
  send
    .mockReturnValueOnce(reply.promise)
    .mockResolvedValueOnce({ status: 202, body: null });
  model.set("count", 5);
  model.save_changes();
  const done = model.send("read");
  await vi.waitFor(() => expect(send).toHaveBeenCalledOnce());
  emit("model.patched", { patch: { id, version: 2, state: { count: 5 } } });
  emit("model.patched", {
    patch: { id, version: 3, state: { count: 6, label: "Peer" } },
  });
  expect(model.get("label")).toBe("Peer");
  reply.resolve(acceptedWrite({ count: 5 }, false, 2));
  await done;
  expect(model.get("count")).toBe(6);
});

it("keeps submitted bytes through a peer's delayed binary-only patch", async () => {
  const { registry, send, emit } = await setup();
  const model = await registry.getModel(id);
  emit("model.patched", { patch: { id, version: 2, state: { pixels: null } } });
  const wire = {
    version: 3,
    state: {},
    buffer_paths: [["pixels"]],
    buffers: ["AQID"],
  };
  send
    .mockResolvedValueOnce({ status: 200, body: { ...wire, patched: false } })
    .mockResolvedValueOnce({ status: 202, body: null });
  const bytes = new DataView(Uint8Array.of(1, 2, 3).buffer);
  model.set("pixels", bytes);
  model.save_changes();
  const done = model.send("read");
  await vi.waitFor(() => expect(send).toHaveBeenCalledOnce());
  expect(model.get("pixels")).toBe(bytes);
  emit("model.patched", { patch: { id, ...wire } });
  await done;
  expect(model.get("pixels")).toBe(bytes);
});

it("rebinds a mounted model after a lost patch and a fresh snapshot without reset", async () => {
  const { registry, send, emit, snapshot, reconnect } = await setup();
  const model = await registry.getModel(id);
  const listener = vi.fn();
  model.on("msg:custom", listener);
  send
    .mockResolvedValueOnce(acceptedWrite({ count: 5 }))
    .mockResolvedValueOnce(acceptedWrite({ count: 7 }, true, 4))
    .mockResolvedValueOnce({ status: 202, body: null });
  model.set("count", 5);
  model.save_changes();
  const obsolete = model.send("obsolete");
  await vi.waitFor(() => expect(send).toHaveBeenCalledOnce());
  expect(await reconnect("malformed")).toBeNull();
  snapshot([{ ...counter, version: 3, state: { count: 6 } }]);
  expect(registry.getModelSync(id)).toBe(model);
  expect(model.get("count")).toBe(6);
  model.set("count", 7);
  model.save_changes();
  const current = model.send("current");
  await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(2));
  emit("model.patched", {
    request_id: send.mock.calls[1][0].headers?.["idempotency-key"],
    patch: { id, version: 4, state: { count: 7 } },
  });
  await Promise.all([obsolete, current]);
  expect(send.mock.calls.map(([call]) => call.body)).toEqual([
    { state: { count: 5 } },
    { state: { count: 7 } },
    { content: "current", buffers: [] },
  ]);
  emit("model.posted", { message: { id, content: "ok" } });
  expect(listener).toHaveBeenCalledOnce();
});

it("preserves a waiting save and its queued message on cursor resume", async () => {
  const { registry, send, emit, reconnect } = await setup();
  const model = await registry.getModel(id);
  send
    .mockResolvedValueOnce(acceptedWrite({ count: 5 }))
    .mockResolvedValueOnce({ status: 202, body: null });
  model.set("count", 5);
  model.save_changes();
  const queued = model.send("draw");
  await vi.waitFor(() => expect(send).toHaveBeenCalledOnce());
  expect(await reconnect("stopped")).toBe("3");
  emit("ready");
  expect(send).toHaveBeenCalledOnce();
  emit("model.patched", {
    request_id: send.mock.calls[0][0].headers?.["idempotency-key"],
    patch: { id, version: 2, state: { count: 5 } },
  });
  await queued;
  expect(send).toHaveBeenCalledTimes(2);
  expect(send.mock.calls[1][0].body).toMatchObject({ content: "draw" });
});
