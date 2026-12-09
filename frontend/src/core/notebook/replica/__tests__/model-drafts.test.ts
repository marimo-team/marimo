/* Copyright 2026 Marimo. All rights reserved. */
import type { NotebookClient } from "@marimo-team/client";
import { createStore } from "jotai/vanilla";
import { expect, it, vi } from "vitest";
import { createModelDrafts } from "../model-drafts";

function setup() {
  const store = createStore();
  const updateModel = vi.fn<NotebookClient["updateModel"]>();
  const first =
    Promise.withResolvers<Awaited<ReturnType<typeof updateModel>>>();
  const accepted = {
    ok: true,
    status: 202,
    data: { id: "m1", request_id: "request" },
  } as const;
  updateModel.mockReturnValueOnce(first.promise).mockResolvedValue(accepted);
  const writes = createModelDrafts(store, () => ({ updateModel }));
  const draft = () => store.get(writes.drafts).get("m1");
  return { writes, draft, updateModel, first, accepted };
}

it("coalesces input while submitting and waits for the latest outcome", async () => {
  const { writes, draft, updateModel, first, accepted } = setup();
  writes.write("m1", 2);
  const firstKey = draft()!.key;
  writes.write("m1", 3);
  writes.write("m1", 4);
  const last = draft()!;
  expect(updateModel).toHaveBeenCalledTimes(1);
  writes.settle("m1", firstKey);
  expect(draft()).toBe(last);
  first.resolve(accepted);
  await first.promise;
  expect(updateModel).toHaveBeenNthCalledWith(
    2,
    "m1",
    { value: 4 },
    { idempotencyKey: last.key },
  );
  writes.settle("m1", undefined);
  writes.settle("m1", firstKey);
  expect(draft()).toBe(last);
  writes.settle("m1", last.key);
  expect(draft()).toBeUndefined();
});

it.each(["forget", "reset"] as const)(
  "drops queued writes on %s",
  async (action) => {
    const { writes, draft, updateModel, first, accepted } = setup();
    writes.write("m1", 2);
    writes.write("m1", 4);
    writes[action]("m1");
    first.resolve(accepted);
    await first.promise;
    expect(draft()).toBeUndefined();
    expect(updateModel).toHaveBeenCalledTimes(1);
  },
);

it("drops a rejected draft so the confirmed record is shown again", async () => {
  const { writes, draft, first } = setup();
  writes.write("m1", 2);
  first.reject(new Error("disconnected"));
  await expect(first.promise).rejects.toThrow("disconnected");
  expect(draft()).toBeUndefined();
});
