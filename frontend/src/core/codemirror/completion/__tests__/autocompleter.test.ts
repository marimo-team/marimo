/* Copyright 2026 Marimo. All rights reserved. */

import { expect, it, vi } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { cellId } from "@/__tests__/branded";
import type { CodeCompletionRequest } from "@/core/network/types";
import { fakeBackend } from "@/core/notebook/replica/__tests__/fixtures";
import { store } from "@/core/state/jotai";
import { AUTOCOMPLETER } from "../Autocompleter";

const send = vi.fn(async ({ id }: CodeCompletionRequest) => {
  AUTOCOMPLETER.resolve(id, null);
  return null;
});
vi.mock("@/core/network/requests", () => ({
  getRequestClient: () => ({ sendCodeCompletionRequest: send }),
}));

it("skips stale completions while the server is attaching the runtime", async () => {
  const replica = MockExecutions.seed(store, []);
  store.set(replica.backendAtom, { ...fakeBackend(), expectsRuntime: true });
  const query = { cellId: cellId("c1"), document: "pri" };

  await expect(AUTOCOMPLETER.request(query)).resolves.toBeNull();
  expect(send).not.toHaveBeenCalled();
  expect(AUTOCOMPLETER.requests.size).toBe(0);

  store.set(replica.runtimeAtom, MockExecutions.runtime());
  await AUTOCOMPLETER.request({ ...query, document: "prin" });
  expect(send).toHaveBeenCalledExactlyOnceWith(
    expect.objectContaining({ document: "prin" }),
  );
});
