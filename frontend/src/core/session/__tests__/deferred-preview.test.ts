/* Copyright 2026 Marimo. All rights reserved. */

import { NotebookEvents } from "@marimo-team/client";
import type { NotebookClient } from "@marimo-team/client";
import type { CellOutput } from "@marimo-team/client/protocol";
import { describe, expect, it, vi } from "vitest";
import { cellId, runId } from "@/__tests__/branded";
import { Deferred } from "@/utils/Deferred";
import { emptySnapshot } from "../../transports/static";
import { createDeferredPreview } from "../deferred-preview";

function example(saved: Partial<CellOutput> = {}) {
  const snapshot = emptySnapshot("embedded");
  const cell: CellOutput = {
    id: cellId("a"),
    notebook_id: "embedded",
    code: "1 + 1",
    name: "_",
    config: {
      column: null,
      disabled: false,
      hide_code: false,
      expand_output: false,
    },
    etag: "embedded:a",
    code_fingerprint: "fingerprint",
    version: 1,
    ...saved,
  };
  const other = { ...cell, id: cellId("b"), etag: "embedded:b" };
  const liveCell = {
    ...cell,
    config: { ...cell.config },
    notebook_id: "runtime-notebook",
    etag: "live-etag",
  };
  const live = {
    notebookKey: "book",
    cells: new Map([
      [cell.id, liveCell],
      [other.id, { ...liveCell, id: other.id, etag: "live-b" }],
    ]),
    client: {
      run: vi.fn<NotebookClient["run"]>().mockResolvedValue({
        ok: true,
        status: 202,
        data: {
          id: runId("run-1"),
          notebook_id: "runtime-notebook",
          runtime_id: "rt-1",
          origin: { kind: "cells", cell_ids: [cell.id] },
          created_at: "2026-10-01T09:20:00Z",
          state: { status: "queued" },
        },
      }),
    },
  };
  const ready = new Deferred<typeof live>();
  const open = vi.fn(() => ready.promise);
  const controller = new AbortController();
  const preview = createDeferredPreview(
    {
      ...snapshot,
      cells: [cell, other],
      document: { ...snapshot.document, order: [cell.id, other.id] },
    },
    { notebookKey: "book", signal: controller.signal, open },
  );
  return { preview, ready, open, controller, live, liveCell };
}

describe("deferred notebook preview", () => {
  it("publishes the saved document without opening a host, then submits the first Run once", async () => {
    const { preview, ready, open, live, controller } = example();
    const stream = new NotebookEvents(preview.backend.transport);
    try {
      await vi.waitFor(() => expect(stream.status).toBe("connected"));
      expect(open).not.toHaveBeenCalled();
      const first = preview.runCell("a");
      const again = preview.runCell("a");
      await Promise.resolve();
      expect(open).toHaveBeenCalledOnce();
      expect(live.client.run).not.toHaveBeenCalled();
      ready.resolve(live);
      await Promise.all([first, again]);
      expect(live.client.run).toHaveBeenCalledExactlyOnceWith({
        cells: [{ id: cellId("a"), etag: "live-etag" }],
        signal: controller.signal,
      });
    } finally {
      stream.close();
      await stream.closed;
    }
  });

  it.each([
    ["changed", { code: "2 + 2" }],
    ["deleted", null],
    ["hidden source", { code: null }],
    ["renamed", { name: "renamed" }],
  ] as const)("refuses a %s cell after admission", async (_, change) => {
    const { preview, ready, live, liveCell } = example();
    const run = preview.runCell("a");
    if (change === null) {
      live.cells.delete(liveCell.id);
    } else {
      live.cells.set(liveCell.id, { ...liveCell, ...change });
    }
    ready.resolve(live);
    await expect(run).rejects.toThrow("saved cell has changed");
    expect(live.client.run).not.toHaveBeenCalled();
  });

  it("rejects admission to a different notebook", async () => {
    const { preview, ready, live } = example();
    ready.resolve({ ...live, notebookKey: "other" });
    await expect(preview.runCell("a")).rejects.toThrow(
      "active notebook changed",
    );
    expect(live.client.run).not.toHaveBeenCalled();
  });

  it("drops the pending gesture when navigation aborts admission", async () => {
    const { preview, controller, ready, live } = example();
    const first = preview.runCell("a");
    await Promise.resolve();
    controller.abort();
    ready.resolve(live);
    await expect(first).rejects.toMatchObject({ name: "AbortError" });
    expect(live.client.run).not.toHaveBeenCalled();
  });

  it("can retry a failed start after an explicit second gesture", async () => {
    const { preview, ready, live, open } = example();
    open.mockRejectedValueOnce(new Error("Admission denied"));
    await expect(preview.runCell("a")).rejects.toThrow("Admission denied");
    expect(live.client.run).not.toHaveBeenCalled();
    ready.resolve(live);
    await preview.runCell("a");
    expect(open).toHaveBeenCalledTimes(2);
    expect(live.client.run).toHaveBeenCalledOnce();
  });

  it("rejects unavailable saved cells before admission", async () => {
    const { preview, open } = example({ code: null });
    await expect(preview.runCell("a")).rejects.toThrow("cannot run");
    await expect(preview.runCell("absent")).rejects.toThrow("cannot run");
    expect(open).not.toHaveBeenCalled();
  });

  it("cancels before an already queued admission can open a host", async () => {
    const { preview, open, controller } = example();
    const run = preview.runCell("a");
    controller.abort();
    await expect(run).rejects.toMatchObject({ name: "AbortError" });
    expect(open).not.toHaveBeenCalled();
  });

  it.each([
    { disabled: true },
    { hide_code: true },
    { column: 1 },
    { expand_output: true },
  ])("refuses a cell reconfigured during admission (%o)", async (change) => {
    const { preview, ready, live, liveCell } = example();
    const run = preview.runCell("a");
    liveCell.config = { ...liveCell.config, ...change };
    ready.resolve(live);
    await expect(run).rejects.toThrow("saved cell has changed");
    expect(live.client.run).not.toHaveBeenCalled();
  });

  it("shares admission across cells and isolates a lost Run response", async () => {
    const { preview, ready, live, open } = example();
    live.client.run.mockRejectedValueOnce(new TypeError("Connection lost"));
    const first = preview.runCell("a");
    const second = preview.runCell("b");
    ready.resolve(live);
    await expect(first).rejects.toThrow("Connection lost");
    await expect(second).resolves.toMatchObject({ ok: true });
    await expect(preview.runCell("a")).rejects.toThrow("Check the live editor");
    expect(open).toHaveBeenCalledOnce();
    expect(
      live.client.run.mock.calls.map(([request]) => request.cells),
    ).toEqual([
      [{ id: cellId("a"), etag: "live-etag" }],
      [{ id: cellId("b"), etag: "live-b" }],
    ]);
  });

  it.each([408, 504])("prevents replay after a %s timeout", async (status) => {
    const { preview, ready, live } = example();
    ready.resolve(live);
    live.client.run.mockResolvedValueOnce({
      ok: false,
      status,
      problem: {
        type: "unknown",
        uri: "urn:timeout",
        status,
        title: "Timeout",
      },
    });
    await expect(preview.runCell("a")).resolves.toMatchObject({
      ok: false,
      status,
    });
    await expect(preview.runCell("a")).rejects.toThrow("Check the live editor");
    expect(live.client.run).toHaveBeenCalledOnce();
  });

  it("accepts a new intentional click after the previous run is acknowledged", async () => {
    const { preview, ready, live } = example();
    ready.resolve(live);
    await preview.runCell("a");
    await preview.runCell("a");
    expect(live.client.run).toHaveBeenCalledTimes(2);
  });
});
