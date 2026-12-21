/* Copyright 2026 Marimo. All rights reserved. */

import { describe, expect, it, vi } from "vitest";
import { Client } from "../client.ts";
import { NotebookClient } from "../notebook/client.ts";
import { CatalogStreamEvent, NotebookStreamEvent } from "../protocol.ts";
import { EventStream } from "../transport/stream.ts";

const record = {
  effective_config: { display: { theme: "dark" } },
  source_values: { user: { display: { theme: "dark" } } },
  sources: [{ id: "user", label: "User configuration", writable: true }],
  provenance: [{ path: ["display", "theme"], source_id: "user" }],
};
const body = {
  source_id: "user",
  changes: [{ path: ["display", "theme"], value: "dark" }],
};

describe("configuration", () => {
  const event = {
    event: "marimo.configuration",
    data: { "marimo.configuration": record },
  };

  it("publishes configuration only on notebook streams", () => {
    expect(CatalogStreamEvent.safeParse(event).success).toBe(false);
    expect(NotebookStreamEvent.parse(event)).toEqual(event);
  });

  it.each([
    ["marimo", 0],
    ["marimo.configuration", 1],
  ] as const)("filters configuration events for kinds=%s", (kind, count) => {
    const stream = new EventStream({ kinds: [kind] }, []);
    const receive = vi.fn();
    stream.subscribe(receive);
    stream.receive(event);
    expect(receive).toHaveBeenCalledTimes(count);
  });

  it("binds notebook updates to the host credentials", async () => {
    const fetch = vi.fn<typeof globalThis.fetch>(
      async () =>
        new Response(JSON.stringify(record), {
          headers: { "Content-Type": "application/json" },
        }),
    );
    const client = new Client(
      "https://example.com/base/api/marimo/v1?workspace=test",
      { token: "token", fetch },
    );
    const options = { idempotencyKey: "config" };
    expect(
      await client
        .notebook("n 1")
        .extensions.configuration.set({ body, options }),
    ).toEqual({ ok: true, status: 200, data: record });
    const requests = fetch.mock.calls.map((call) => new Request(...call));
    expect(requests.map((request) => request.url)).toEqual([
      "https://example.com/base/api/marimo/v1/extensions/marimo.configuration/notebooks/n%201?workspace=test",
    ]);
    for (const request of requests) {
      expect(request.method).toBe("PATCH");
      expect(request.headers.get("Authorization")).toBe("Bearer token");
      expect(request.headers.get("Idempotency-Key")).toBe("config");
      expect(await request.json()).toEqual(body);
    }
  });

  it("returns invalid-request problems over the worker call transport", async () => {
    const problem = {
      type: "urn:marimo:problem:invalid-request",
      status: 400,
      title: "Invalid request",
      detail: "display.theme: Invalid theme",
    };
    const send = vi.fn(async () => ({ status: 400, body: problem }));
    const notebook = NotebookClient.unstable_over(send, { notebookId: "n1" });
    const result = await notebook.extensions.configuration.set({
      body,
      options: { idempotencyKey: "config" },
    });
    expect(result).toEqual({ ok: false, status: 400, problem });
    expect(send.mock.calls).toEqual([
      [
        {
          operation: "notebook.extensions.configuration.set",
          params: { notebook_id: "n1" },
          headers: { "idempotency-key": "config" },
          body,
        },
      ],
    ]);
  });
});
