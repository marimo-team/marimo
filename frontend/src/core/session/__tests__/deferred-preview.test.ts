/* Copyright 2026 Marimo. All rights reserved. */

import { NotebookEvents } from "@marimo-team/client";
import type { NotebookClient } from "@marimo-team/client";
import type { CellOutput } from "@marimo-team/client/protocol";
import { describe, expect, it, vi } from "vitest";
import { cellId } from "@/__tests__/branded";
import { Deferred } from "@/utils/Deferred";
import { emptySnapshot } from "../../transports/static";
import { createDeferredPreview } from "../deferred-preview";

function example() {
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
  };
  const liveCell = {
    ...cell,
    notebook_id: "runtime-notebook",
    etag: "live-etag",
  };
  const live = {
    notebookKey: "book",
    cells: new Map([[cell.id, liveCell]]),
    client: { run: vi.fn<NotebookClient["run"]>() },
  };
  const ready = new Deferred<typeof live>();
  const open = vi.fn(() => ready.promise);
  const controller = new AbortController();
  const preview = createDeferredPreview(
    {
      ...snapshot,
      cells: [cell],
      document: { ...snapshot.document, order: [cell.id] },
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

  it.each(["changed", "deleted", "other notebook", "hidden source"] as const)(
    "refuses a %s target",
    async (change) => {
      const { preview, ready, live, liveCell } = example();
      const first = preview.runCell("a");
      if (change === "deleted") {
        live.cells.delete(liveCell.id);
      }
      if (change === "changed") {
        liveCell.code = "2 + 2";
      }
      if (change === "hidden source") {
        liveCell.code = null;
      }
      if (change === "other notebook") {
        live.notebookKey = "other";
      }
      ready.resolve(live);
      await expect(first).rejects.toThrow(
        change === "other notebook"
          ? "active notebook changed"
          : "saved cell has changed",
      );
      expect(live.client.run).not.toHaveBeenCalled();
    },
  );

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
});
