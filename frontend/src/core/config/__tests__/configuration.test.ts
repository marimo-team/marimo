/* Copyright 2026 Marimo. All rights reserved. */

import { NotebookClient } from "@marimo-team/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  configurationRecord,
  seedConfiguration,
} from "@/__mocks__/configuration";
import { fakeBackend } from "@/core/notebook/replica/__tests__/fixtures";
import {
  activeNotebookReplicaAtom,
  activeNotebookFrameAtom,
} from "@/core/session/active-notebook";
import { store } from "@/core/state/jotai";
import { resolvedMarimoConfigAtom } from "../config";
import { saveConfiguration } from "../configuration";

afterEach(() => {
  store.set(activeNotebookReplicaAtom, null);
  store.set(activeNotebookFrameAtom, null);
});

function setup(send: Parameters<typeof NotebookClient.unstable_over>[0]) {
  const replica = seedConfiguration(store);
  const backend = fakeBackend();
  store.set(replica.backendAtom, {
    ...backend,
    notebook: (id) => ({
      ...backend.notebook(id),
      extensions: NotebookClient.unstable_over(send, { notebookId: id })
        .extensions,
    }),
  });
  return replica;
}

describe("configuration mutations", () => {
  it("uses the notebook command and waits for events to change confirmed state", async () => {
    const response = configurationRecord();
    response.effective_config.display = { theme: "dark" };
    const send = vi.fn(async () => ({ status: 200, body: response }));
    const replica = setup(send);
    const before = store.get(resolvedMarimoConfigAtom);
    await saveConfiguration([{ path: ["display", "theme"], value: "dark" }]);
    expect(send).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({
        operation: "notebook.extensions.configuration.set",
        body: {
          source_id: "user",
          changes: [{ path: ["display", "theme"], value: "dark" }],
        },
      }),
    );
    expect(store.get(resolvedMarimoConfigAtom)).toBe(before);
    store.set(replica.configurationAtom, response);
    expect(store.get(resolvedMarimoConfigAtom).display.theme).toBe("dark");
  });

  it("routes resets to the selected source and rejects read-only destinations", async () => {
    const record = configurationRecord();
    record.sources.push(
      { id: "project", label: "Project", writable: true },
      { id: "notebook", label: "Notebook", writable: false },
    );
    const send = vi.fn(async () => ({ status: 200, body: record }));
    const replica = setup(send);
    store.set(replica.configurationAtom, record);
    const changes = [{ path: ["display", "theme"], unset: true }];
    await saveConfiguration(changes, "project");
    expect(send).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ body: { source_id: "project", changes } }),
    );
    await expect(saveConfiguration(changes, "notebook")).rejects.toThrow(
      "read-only",
    );
    expect(send).toHaveBeenCalledOnce();
  });

  it("surfaces backend validation detail without changing confirmed state", async () => {
    setup(async () => ({
      status: 400,
      body: {
        type: "urn:marimo:problem:invalid-request",
        title: "Invalid request",
        status: 400,
        detail: "display.theme: Invalid theme",
      },
    }));
    const before = store.get(resolvedMarimoConfigAtom);
    await expect(
      saveConfiguration([{ path: ["display", "theme"], value: "invalid" }]),
    ).rejects.toThrow("display.theme: Invalid theme");
    expect(store.get(resolvedMarimoConfigAtom)).toBe(before);
  });

  it("serializes saves and cancels queued work after switching notebooks", async () => {
    const first = Promise.withResolvers<{
      status: number;
      body: ReturnType<typeof configurationRecord>;
    }>();
    const send = vi.fn(() => first.promise);
    const replica = setup(send);
    const one = saveConfiguration([
      { path: ["display", "theme"], value: "dark" },
    ]);
    await vi.waitFor(() => expect(send).toHaveBeenCalledOnce());
    const two = saveConfiguration([
      { path: ["display", "theme"], value: "light" },
    ]);
    const failure = two.catch((error: unknown) => error);
    expect(send).toHaveBeenCalledOnce();
    store.set(activeNotebookReplicaAtom, null);
    first.resolve({ status: 200, body: configurationRecord() });
    await one;
    expect(await failure).toMatchObject({
      message: "The notebook changed before configuration could be saved.",
    });
    expect(send).toHaveBeenCalledOnce();
    expect(store.get(replica.configurationAtom)).toEqual(configurationRecord());
  });

  it("rejects writes with no notebook or a read-only user source", async () => {
    await expect(
      saveConfiguration([{ path: ["display", "theme"], value: "dark" }]),
    ).rejects.toThrow("editable notebook");
    const send = vi.fn();
    const replica = setup(send);
    const record = configurationRecord();
    record.sources[0].writable = false;
    store.set(replica.configurationAtom, record);
    await expect(
      saveConfiguration([{ path: ["display", "theme"], value: "dark" }]),
    ).rejects.toThrow("editable notebook");
    expect(send).not.toHaveBeenCalled();
  });
});
