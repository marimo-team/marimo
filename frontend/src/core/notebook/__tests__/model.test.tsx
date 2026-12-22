/* Copyright 2026 Marimo. All rights reserved. */

import { act, renderHook } from "@testing-library/react";
import { Provider } from "jotai";
import { expect, expectTypeOf, it, vi } from "vitest";
import { z } from "zod";
import { mockModel } from "@/__mocks__/model";
import type { JotaiStore } from "@/core/state/jotai";
import { useWidgetModel } from "../model";

const Counter = {
  id: "counter",
  config: z.object({ max: z.number() }),
  state: z.object({ count: z.number(), label: z.string().nullable() }),
};
const counter = {
  id: "m",
  contract: Counter.id,
  config: { max: 10 },
  state: { count: 0, label: "Initial" },
};

function renderCounter(store: JotaiStore) {
  return renderHook(
    () => {
      const model = useWidgetModel(Counter, counter.id);
      return model.status === "ready" ? model : null;
    },
    {
      wrapper: ({ children }) => <Provider store={store}>{children}</Provider>,
    },
  );
}

it("shares a draft across mounts and drops it when the session ends", async () => {
  const first = mockModel(counter);
  const view = renderCounter(first.store);
  const patch = view.result.current!.patch;
  act(() => patch({ count: 1 }));
  view.unmount();

  const { result } = renderCounter(first.store);
  expect(result.current?.state.count).toBe(1);
  act(() => result.current?.patch({ count: 2 }));
  expect(first.send).toHaveBeenCalledOnce();

  act(() => first.stop());
  expect(first.store.get(first.session.drafts).size).toBe(0);
  const second = await act(() => mockModel(counter, first.store));
  expect(result.current?.state.count).toBe(0);
  act(() => patch({ count: 3 }));
  await act(async () =>
    first.reply.resolve({ status: 200, body: { state: { count: 1 } } }),
  );
  expect(first.send).toHaveBeenCalledOnce();
  expect(second.send).not.toHaveBeenCalled();
  expect(result.current?.state.count).toBe(0);
});

it("keeps untouched fields live while a draft waits for its own patch", async () => {
  const { store, reply, publish } = mockModel(counter);
  const { result } = renderCounter(store);
  type Model = NonNullable<typeof result.current>;
  expectTypeOf<Model["state"]>().toEqualTypeOf<
    z.output<typeof Counter.state>
  >();
  expectTypeOf<Model["patch"]>()
    .parameter(0)
    .toEqualTypeOf<Partial<Model["state"]>>();

  act(() => result.current?.patch({ count: 1 }));
  await act(async () =>
    reply.resolve({ status: 200, body: { state: { count: 1 } } }),
  );
  act(() => publish({ count: 0, label: null }));
  expect(result.current?.state).toEqual({ count: 1, label: null });
  act(() => publish({ count: 1, label: null }));
  act(() => publish({ count: 2, label: "Remote" }));
  expect(result.current?.state).toEqual({ count: 2, label: "Remote" });
});

function setupCounter() {
  const model = mockModel(counter);
  const { store, session } = model;
  const patch = (changes: Partial<z.input<typeof Counter.state>>) =>
    store.set(session.patchAtom, {
      id: counter.id,
      contract: Counter,
      changes,
    });
  const draft = () => store.get(session.drafts).get(counter.id)?.changes;
  return { ...model, patch, draft };
}

it("keeps a draft when another client writes the same field first", async () => {
  const { store, reply, publish, send } = mockModel(counter);
  const { result } = renderCounter(store);
  act(() => result.current?.patch({ count: 1 }));
  act(() => publish({ count: 2, label: "Remote" }, "other"));
  await act(async () =>
    reply.resolve({ status: 200, body: { state: { count: 1 } } }),
  );
  expect(result.current?.state).toEqual({ count: 1, label: "Remote" });
  const requestId = send.mock.calls[0][0].headers?.["idempotency-key"];
  act(() => publish({ count: 1, label: "Remote" }, requestId));
  act(() => publish({ count: 3, label: "Remote" }, "other"));
  expect(result.current?.state.count).toBe(3);
});

it("accepts a later remote edit when our stream event precedes the reply", async () => {
  const { patch, publish, send, reply, draft } = setupCounter();
  patch({ count: 1 });
  const requestId = send.mock.calls[0][0].headers?.["idempotency-key"];
  expect(requestId).toBeTruthy();
  publish({ count: 1, label: "Initial" }, requestId);
  publish(counter.state, "other");
  reply.resolve({ status: 200, body: { state: { count: 1 } } });
  await vi.waitFor(() => expect(draft()).toBeUndefined());
});

it("clears a no-op write without a stream event", async () => {
  const { patch, reply, draft } = setupCounter();
  patch({ count: 0 });
  reply.resolve({ status: 200, body: { state: { count: 0 } } });
  await vi.waitFor(() => expect(draft()).toBeUndefined());
});

it("sends the latest queued edits together", async () => {
  const { send, reply, publish, patch, draft } = setupCounter();
  const next = { count: 3, label: null };
  send.mockResolvedValueOnce({ status: 200, body: { state: next } });
  patch({ count: 1 });
  patch({ count: 2 });
  patch({ label: null });
  patch({ count: 3 });
  expect(draft()).toEqual(next);
  expect(send).toHaveBeenCalledOnce();

  // The queued label is now a no-op. Only count will change on the stream.
  publish({ count: 1, label: null });
  reply.resolve({ status: 200, body: { state: { count: 1 } } });
  await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(2));
  expect(send.mock.calls[1][0].body).toEqual({ state: next });
  publish(next);
  await vi.waitFor(() => expect(draft()).toBeUndefined());
});

it("rolls back only the rejected fields and keeps the queued edit", async () => {
  const { send, reply, publish, patch, draft } = setupCounter();
  send.mockResolvedValueOnce({
    status: 200,
    body: { state: { label: "Local" } },
  });
  patch({ count: 4 });
  patch({ label: "Local" });
  reply.resolve({
    status: 400,
    body: {
      status: 400,
      title: "Invalid count",
      type: "urn:marimo:problem:invalid",
    },
  });
  await vi.waitFor(() => expect(send).toHaveBeenCalledTimes(2));
  expect(draft()).toEqual({
    label: "Local",
  });
  expect(send.mock.calls[1][0].body).toEqual({ state: { label: "Local" } });
  publish({ count: 0, label: "Local" });
  await vi.waitFor(() => expect(draft()).toBeUndefined());
});
