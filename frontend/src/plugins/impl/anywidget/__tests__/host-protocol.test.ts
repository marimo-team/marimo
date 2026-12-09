/* Copyright 2026 Marimo. All rights reserved. */
// @vitest-environment jsdom

import type { NotebookClient, NotebookTransport } from "@marimo-team/client";
import { createStore } from "jotai/vanilla";
import { expect, it, onTestFinished, vi } from "vitest";
import { createNotebookReplica } from "@/core/notebook/replica";
import { fakeBackend } from "@/core/notebook/replica/__tests__/fixtures";
import { type Base64String, base64ToDataView } from "@/utils/json/base64";
import { connectHostWidgets } from "../host-protocol";
import { WidgetRegistry } from "../registry";
import type { WidgetModelId } from "../types";

const id = "comm-1" as WidgetModelId;
const time = "2026-10-01T09:21:13Z";
const notebook = {
  id: "n1",
  project_id: "p1",
  path: null,
  name: "Widget",
  operations: ["model.update", "model.send"],
  modified_at: null,
};

async function setup() {
  const store = createStore();
  const replica = createNotebookReplica(store);
  const registry = new WidgetRegistry();
  const lifetime = new AbortController();
  const widgets = connectHostWidgets({
    store,
    replica,
    registry,
    signal: lifetime.signal,
  });
  const opened = Promise.withResolvers<(message: unknown) => void>();
  const transport: NotebookTransport = ({ signal }, handlers) =>
    new Promise((resolve) => {
      handlers.open();
      opened.resolve(handlers.message);
      signal.addEventListener("abort", () => resolve());
    });
  const fake = fakeBackend({ transport });
  const receipt = {
    ok: true,
    status: 202,
    data: { id, request_id: "accepted" },
  } as const;
  const update = vi.fn<NotebookClient["updateModel"]>(async () => receipt);
  const send = vi.fn<NotebookClient["sendModel"]>(async () => receipt);
  const disconnect = replica.connect(
    {
      ...fake,
      notebook: (id) => ({
        ...fake.notebook(id),
        updateModel: update,
        sendModel: send,
      }),
    },
    {
      onNotification: vi.fn(),
      onCustomMessage(id, content, buffers) {
        widgets.receive(
          id,
          content,
          buffers.map((b) => base64ToDataView(b as Base64String)),
        );
      },
      onModelUpdate: widgets.settle,
    },
  );
  onTestFinished(() => {
    lifetime.abort();
    disconnect();
  });
  const receive = await opened.promise;
  const record = (count: number, bytes = "AP8=") =>
    receive({
      event: "model",
      data: {
        model: {
          id,
          contract: "anywidget.v1",
          config: {},
          state: {
            count,
            text: "saved",
            data: [null],
            buffer_paths: [["data", 0]],
            buffers: [bytes],
          },
        },
      },
    });
  receive({ event: "notebook", data: { notebook } });
  record(0);
  receive({ event: "ready", id: "1", data: {} });
  const model = await registry.getModel(id);
  const ack = (key: string | undefined, outcome: "failed" | "applied") =>
    receive({
      event: "model.update",
      data: { update: { id, outcome, state: {} }, request_id: key, time },
    });
  return { model, registry, update, send, record, ack, receive, receipt };
}

it("keeps unsaved and pending traits and restores rejected values", async () => {
  const { model, update, record, ack, receive } = await setup();
  expect(model.get("data")[0].getUint8(1)).toBe(255);
  model.set("text", "unsaved");
  record(1);
  expect(model.get("text")).toBe("unsaved");
  model.save_changes();
  await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(1));
  model.set("count", 4);
  model.save_changes();
  await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(2));
  model.set("count", 7);
  model.save_changes();
  await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(3));
  expect(update.mock.calls.map((call) => call[1])).toEqual([
    { text: "unsaved" },
    { count: 4 },
    { count: 7 },
  ]);
  record(4);
  ack(update.mock.calls[1][2]?.idempotencyKey, "applied");
  receive({
    event: "model.update.requested",
    data: {
      request: { id },
      request_id: update.mock.calls[2][2]?.idempotencyKey,
      time,
    },
  });
  expect(model.get("count")).toBe(7);
  ack(update.mock.calls[2][2]?.idempotencyKey, "failed");
  expect(model.get("count")).toBe(4);
  ack(update.mock.calls[0][2]?.idempotencyKey, "failed");
  expect(model.get("text")).toBe("saved");

  model.set("count", 5);
  model.save_changes();
  await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(4));
  model.set("count", 6);
  record(5);
  ack(update.mock.calls[3][2]?.idempotencyKey, "applied");
  expect(model.get("count")).toBe(6);
  model.save_changes();
  await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(5));
  expect(update.mock.calls[4][1]).toEqual({ count: 6 });
});

it("restores confirmed bytes after a widget mutates a trait in place", async () => {
  const { model, update, record, ack } = await setup();
  for (const [index, expected] of [255, 42].entries()) {
    if (index === 1) {
      record(1, "ACo=");
    }
    const data = model.get("data");
    data[0].setUint8(1, 10);
    model.set("data", data);
    model.save_changes();
    await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(index + 1));
    ack(update.mock.calls[index][2]?.idempotencyKey, "failed");
    expect(model.get("data")[0].getUint8(1)).toBe(expected);
  }
});

it("combines waiting trait patches on each side of a custom send", async () => {
  const { model, update, send, receipt } = await setup();
  const first = Promise.withResolvers<typeof receipt>();
  update.mockReturnValueOnce(first.promise);
  function save(key: string, value: unknown) {
    model.set(key, value);
    model.save_changes();
  }
  save("count", 1);
  await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(1));
  save("text", "before");
  save("count", 2);
  save("data", [new DataView(new Uint8Array([42]).buffer)]);
  save("count", 3);
  save("data", [new DataView(new Uint8Array([0, 255]).buffer)]);
  const ping = model.send({ ping: true });
  save("count", 4);
  save("count", 5);
  save("text", "after");
  expect(update).toHaveBeenCalledTimes(1);
  expect(send).not.toHaveBeenCalled();
  first.resolve(receipt);
  await ping;
  await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(3));
  expect(update.mock.calls.map((call) => call[1])).toEqual([
    { count: 1 },
    {
      count: 3,
      text: "before",
      data: [null],
      buffers: ["AP8="],
      buffer_paths: [["data", 0]],
    },
    { count: 5, text: "after" },
  ]);
  expect(send).toHaveBeenCalledTimes(1);
  expect(send.mock.invocationCallOrder[0]).toBeGreaterThan(
    update.mock.invocationCallOrder[1],
  );
  expect(send.mock.invocationCallOrder[0]).toBeLessThan(
    update.mock.invocationCallOrder[2],
  );
});

it("submits each binary trait path with a single copy of its bytes", async () => {
  const { model, update } = await setup();
  const bytes = new Uint8Array([42, 0, 255, 128, 42]);
  model.set("data", [new DataView(bytes.buffer, 1, 3)]);
  model.save_changes();
  await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(1));
  expect(update.mock.calls[0][1]).toEqual({
    data: [null],
    buffers: ["AP+A"],
    buffer_paths: [["data", 0]],
  });
});

it("sends the exact view once and delivers only kernel messages to msg:custom", async () => {
  const { model, registry, send, receive, receipt } = await setup();
  const observer = await setup();
  const listener = vi.fn();
  const observed = vi.fn();
  model.on("msg:custom", listener);
  observer.model.on("msg:custom", observed);
  await model.send({ ping: true }, undefined, [
    new Uint8Array([9, 0, 255, 128, 9]).subarray(1, 4),
  ]);
  expect(send).toHaveBeenCalledExactlyOnceWith(
    id,
    {
      message: { contract: "marimo.custom.v1", content: { ping: true } },
      buffers: ["AP+A"],
    },
    expect.anything(),
  );
  const request = {
    event: "model.send.requested",
    data: { request: { id }, request_id: receipt.data.request_id, time },
  };
  receive(request);
  observer.receive(request);
  expect(listener).not.toHaveBeenCalled();
  expect(observed).not.toHaveBeenCalled();
  const reply = {
    event: "model.message",
    data: {
      message: {
        id,
        payload: { contract: "marimo.custom.v1", content: { pong: true } },
        buffers: ["AP+A"],
      },
      time,
    },
  };
  receive(reply);
  observer.receive(reply);
  expect(listener).toHaveBeenCalledTimes(1);
  expect(observed.mock.calls).toEqual(listener.mock.calls);
  expect(observer.send).not.toHaveBeenCalled();
  const [content, buffers] = listener.mock.calls[0];
  expect(content).toEqual({ pong: true });
  expect(new Uint8Array(buffers[0].buffer)).toEqual(
    new Uint8Array([0, 255, 128]),
  );
  receive({ event: "model.removed", data: { id } });
  expect(registry.getModelSync(id)).toBeUndefined();
  await expect(model.send({})).rejects.toThrow(/abort/i);
  expect(send).toHaveBeenCalledTimes(1);
});

it("keeps the shared model through reset and drops pending state", async () => {
  const { model, registry, update, receive, record } = await setup();
  model.set("count", 9);
  model.save_changes();
  await vi.waitFor(() => expect(update).toHaveBeenCalledTimes(1));
  receive({ event: "reset", data: {} });
  expect(registry.getModelSync(id)).toBe(model);
  await expect(model.send({})).rejects.toThrow(/abort/i);
  receive({ event: "notebook", data: { notebook } });
  record(2);
  receive({ event: "ready", data: {}, id: "2" });
  expect(registry.getModelSync(id)).toBe(model);
  expect(model.get("count")).toBe(2);
});
