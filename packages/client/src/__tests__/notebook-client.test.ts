/* Copyright 2026 Marimo. All rights reserved. */

import NodeFs from "node:fs";
import NodeUrl from "node:url";
import { afterEach, describe, expect, expectTypeOf, it, vi } from "vitest";
import { z } from "zod";
import {
  NotebookClient,
  type unstable_NotebookCall,
} from "../notebook/client.ts";
import type { ExtensionId, OperationsBelow, ProblemOf } from "../request.ts";
import * as Protocol from "../protocol.ts";
import {
  AnyWidget,
  Chat,
  type ChatEvent,
  type ChatState,
  type SearchTableArgs,
  type SearchTableResponseOutput,
  Slider,
  type SliderConfigOutput,
  type SliderState,
  Table,
} from "../widgets/index.ts";

const fixtures = new NodeUrl.URL(
  "../../../../protocols/host/fixtures/",
  import.meta.url,
);

function readFixture(name: string): unknown {
  return JSON.parse(
    NodeFs.readFileSync(new NodeUrl.URL(name, fixtures), "utf8"),
  );
}

function json(status: number, body: unknown, type = "application/json") {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": type },
  });
}

const notebookUrl = "http://127.0.0.1:2718/api/marimo/v1/notebooks/n1";

/** A notebook client whose requests are answered by `answer`. */
function connect(answer: (request: Request) => Response, url = notebookUrl) {
  const fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
    answer(new Request(input, init)),
  );
  const notebook = new NotebookClient(url, {
    token: "secret",
    fetch,
  });
  const sent = () => new Request(...fetch.mock.calls[0]);
  return { notebook, fetch, sent };
}

async function expectModelRequest(
  request: Request,
  expected: {
    method: "PATCH" | "POST";
    path: string;
    key: string;
    body: unknown;
  },
) {
  expect(request.method).toBe(expected.method);
  expect(request.url).toBe(`${notebookUrl}/models/${expected.path}`);
  expect(request.headers.get("Idempotency-Key")).toBe(expected.key);
  expect(await request.json()).toEqual(expected.body);
}

type NotebookOperationId = OperationsBelow<"/notebooks/{notebook_id}">;

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("NotebookClient.model", () => {
  const record = Protocol.Model.parse(
    readFixture("../experimental/model/fixtures/model.json"),
  );

  const tableRecord = {
    id: "fruit",
    contract: Table.id,
    state: { value: [] },
    config: {
      label: null,
      data: "[]",
      "total-rows": 1,
      "total-columns": 1,
      "max-columns": 20,
      "banner-text": "",
      pagination: true,
      "page-size": 10,
      "show-filters": true,
      "show-download": true,
      "show-search": true,
      "show-column-summaries": false,
      "show-data-types": false,
      "show-page-size-selector": true,
      "show-column-explorer": false,
      "show-chart-builder": false,
      "row-headers": [],
      "hidden-columns": [],
      "has-stable-row-id": true,
      lazy: false,
      preload: false,
    },
  };

  it("binds declared RPCs to a model ID and preserves omitted arguments", async () => {
    const page = readFixture(
      "../experimental/model/fixtures/call-response.json",
    );
    const { notebook, sent } = connect(() => json(200, page));
    expectTypeOf(notebook).not.toHaveProperty("callModel");
    const table = notebook.model(tableRecord, Table);
    const slider = notebook.model(record, Slider);
    expectTypeOf(slider.rpcs).not.toHaveProperty("search");
    expect(slider.rpcs).not.toHaveProperty("search");
    expectTypeOf(table.rpcs.search)
      .parameter(0)
      .toEqualTypeOf<SearchTableArgs>();
    const args = Protocol.ModelCallRequest.parse(
      readFixture("../experimental/model/fixtures/call-request.json"),
    );
    const result = await table.rpcs.search(
      {
        page_number: 0,
        page_size: 10,
        query: "apple",
        sort: undefined,
        filters: undefined,
      },
      { idempotencyKey: "page" },
    );
    expectTypeOf(result).toEqualTypeOf<SearchTableResponseOutput>();
    expect(result).toEqual(Table.rpcs.search.result.parse(page));
    await expectModelRequest(sent(), {
      method: "POST",
      path: "fruit/calls/search",
      key: "page",
      body: args,
    });
  });

  it("rejects unknown argument fields before sending a call", async () => {
    const { notebook, fetch } = connect(() => json(200, {}));
    const { search, get_export_metadata } = notebook.model(
      tableRecord,
      Table,
    ).rpcs;
    const args = { page_number: 0, page_size: 1 };
    const typo = { ...args, qurey: "tea" };
    const sort = [{ by: "fruit", descending: true, extra: 123 }];
    const filters = { children: [{ children: [], extra: 123 }] };
    await expect(search(typo)).rejects.toThrow(z.ZodError);
    await expect(search({ ...args, sort })).rejects.toThrow(z.ZodError);
    await expect(search({ ...args, filters })).rejects.toThrow(z.ZodError);
    // @ts-expect-error This RPC takes no arguments.
    await expect(get_export_metadata({ extra: true })).rejects.toThrow(
      z.ZodError,
    );
    expect(fetch).not.toHaveBeenCalled();
  });

  it("preserves omitted nested arguments and explicit nulls on the wire", async () => {
    const { notebook, sent } = connect(() =>
      json(200, { data: "[]", total_rows: 0, extra: true }),
    );
    const table = notebook.model(tableRecord, Table);
    const args = {
      page_number: 0,
      page_size: 1,
      query: null,
      filters: {
        children: [{ column_id: "fruit", operator: "is_null" as const }],
      },
    };
    const result = await table.rpcs.search(args);
    expect(result.total_rows).toBe(0);
    expect(await sent().json()).toEqual(args);
  });

  it("preserves open trait and message payloads", () => {
    const traits = { count: 7, palette: { accent: "orange" } };
    expect(AnyWidget.state.parse(traits)).toEqual(traits);
    const message = { action: "zoom", extent: [10, 50] };
    expect(AnyWidget.messages.parse(message)).toEqual(message);
  });

  it("validates search arguments and the private response", async () => {
    const { notebook, fetch, sent } = connect(() =>
      json(200, { data: "[]", total_rows: "0" }),
    );
    const { search } = notebook.model(tableRecord, Table).rpcs;
    const args = { page_number: 0, page_size: 1, max_columns: null };
    // @ts-expect-error The contract requires an integer page size.
    await expect(search({ ...args, page_size: "1" })).rejects.toThrow(
      z.ZodError,
    );
    const filters = {
      children: [
        { children: [{ column_id: "fruit", operator: "invalid" as const }] },
      ],
    };
    // @ts-expect-error Nested conditions require a valid operator.
    await expect(search({ ...args, filters })).rejects.toThrow(z.ZodError);
    expect(fetch).not.toHaveBeenCalled();
    await expect(search(args)).rejects.toThrow(z.ZodError);
    expect(await sent().json()).toEqual(args);
  });

  it("rejects RPCs with the host problem as the cause", async () => {
    const problem = readFixture("problems/not-found.json");
    const { notebook } = connect(() =>
      json(404, problem, "application/problem+json"),
    );
    const table = notebook.model(tableRecord, Table);
    await expect(
      table.rpcs.search({ page_number: 0, page_size: 1 }),
    ).rejects.toMatchObject({ cause: problem });
  });

  it("separates live chat events from the saved transcript", async () => {
    const state: ChatState = {
      value: {
        messages: [
          {
            role: "assistant",
            id: "reply",
            content: null,
            parts: [{ type: "data-source", data: { pages: [1, 2] } }],
          },
        ],
      },
    };
    const { notebook, sent } = connect(() =>
      json(200, { state, version: 2, patched: true }),
    );
    const chat = notebook.model(
      {
        id: "chat",
        contract: Chat.id,
        config: {
          label: null,
          "show-configuration-controls": false,
          "allow-attachments": false,
          config: {
            max_tokens: 100,
            temperature: 1,
            top_p: 1,
            top_k: 40,
            frequency_penalty: 0,
            presence_penalty: 0,
          },
        },
        state: { value: { messages: [] } },
      },
      Chat,
    );
    expectTypeOf(chat.state).toEqualTypeOf<ChatState>();
    const event = Chat.messages.parse({
      type: "finish",
      message_id: "turn",
      status: "client",
    });
    expectTypeOf(event).toEqualTypeOf<ChatEvent>();
    expect(Chat.messages.safeParse({ ...event, status: "other" }).success).toBe(
      false,
    );
    expect(chat.state.value.messages).toEqual([]);
    const { messages } = state.value;
    const result = await chat.patch({
      value: { messages, reply_to: event.message_id },
    });
    expect(await sent().json()).toEqual({
      state: { value: { messages, reply_to: "turn" } },
    });
    expect(result).toMatchObject({ ok: true, data: { state } });
  });

  it("binds a typed slider snapshot and returns the confirmed value", async () => {
    const confirmed = { state: { value: 4 }, version: 2, patched: true };
    const { notebook, sent } = connect(() => json(200, confirmed));
    const slider = notebook.model(record, Slider);
    expectTypeOf(slider.config).toEqualTypeOf<SliderConfigOutput>();
    expectTypeOf(slider.state).toEqualTypeOf<SliderState>();
    expectTypeOf(slider.patch)
      .parameter(0)
      .toEqualTypeOf<Partial<SliderState>>();
    expect(slider.config.orientation).toBe("horizontal");
    const result = await slider.patch({ value: 4.1 });
    expect(result).toEqual({ ok: true, status: 200, data: confirmed });
    if (result.ok) {
      expectTypeOf(result.data.state).toEqualTypeOf<Partial<SliderState>>();
    }
    expect(slider.state).toEqual({ value: 3 });
    expect(sent().url).toBe(`${notebookUrl}/models/${record.id}`);
  });

  it("rejects mismatched records and invalid writes before transport", async () => {
    const { notebook, fetch } = connect(() => json(200, {}));
    expect(() =>
      notebook.model({ ...record, contract: "marimo.ui.slider.v2" }, Slider),
    ).toThrow("marimo.ui.slider.v2");
    expect(() => notebook.model({ ...record, config: {} }, Slider)).toThrow(
      z.ZodError,
    );
    expect(() => notebook.model({ ...record, state: {} }, Slider)).toThrow(
      z.ZodError,
    );
    const slider = notebook.model(record, Slider);
    // @ts-expect-error Configuration fields are not writable.
    await expect(slider.patch({ start: 1 })).rejects.toThrow(z.ZodError);
    // @ts-expect-error The slider wire value is numeric.
    await expect(slider.patch({ value: "4" })).rejects.toThrow(z.ZodError);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("preserves a host rejection", async () => {
    const problem = readFixture("problems/not-found.json");
    const { notebook } = connect(() =>
      json(404, problem, "application/problem+json"),
    );
    expect(await notebook.model(record, Slider).patch({ value: 4 })).toEqual({
      ok: false,
      status: 404,
      problem,
    });
  });

  it.each([
    { state: {}, error: "Missing confirmed field: value" },
    { state: { value: "4" }, error: z.ZodError },
  ])("rejects invalid confirmations $state", async ({ state, error }) => {
    const { notebook } = connect(() =>
      json(200, { state, version: 2, patched: true }),
    );
    await expect(
      notebook.model(record, Slider).patch({ value: 4 }),
    ).rejects.toThrow(error);
  });

  it("keeps omitted defaults out of partial writes and replies", async () => {
    const contract = {
      id: "example.v1",
      config: z.object({}),
      state: z.object({
        value: z.number(),
        label: z.string().nullable().default("x"),
      }),
    };
    const write = { state: { value: 5 } };
    const confirmed = { ...write, version: 1, patched: false };
    const { notebook, send } = over(() => ({ status: 200, body: confirmed }));
    const model = notebook.model(
      { ...record, contract: contract.id },
      contract,
    );
    expect(model.state.label).toBe("x");
    const result = await model.patch(write.state, { idempotencyKey: "edit" });
    expect(send.mock.calls[0][0]).toMatchObject({
      body: write,
      headers: { "idempotency-key": "edit" },
    });
    expect(result).toEqual({ ok: true, status: 200, data: confirmed });
  });
});

describe("NotebookClient", () => {
  it("replaces breakpoints for its notebook below the configured host base", async () => {
    const cells = { c1: [2, 5] };
    const record = { cells };
    const { notebook, sent } = connect(
      () => json(200, record),
      "https://example.com/prefix/api/marimo/v1/notebooks/n%201/?workspace=demo",
    );
    const result = await notebook.extensions.breakpoints.replace({
      body: { cells },
      options: { idempotencyKey: "set-lines" },
    });
    expect(result).toEqual({ ok: true, status: 200, data: record });
    const request = sent();
    expect(request.method).toBe("PUT");
    expect(request.url).toBe(
      "https://example.com/prefix/api/marimo/v1/extensions/marimo.breakpoints/notebooks/n%201?workspace=demo",
    );
    expect(request.headers.get("Authorization")).toBe("Bearer secret");
    expect(request.headers.get("Idempotency-Key")).toBe("set-lines");
    expect(await request.json()).toEqual({ cells });
  });

  it("returns the runtime's confirmed model fields", async () => {
    const confirmed = { state: { value: 4 }, version: 2, patched: true };
    const { notebook, sent } = connect(() => json(200, confirmed));
    const write = { state: { value: 4.1 } };
    expect(
      await notebook.writeModel("my slider", write, {
        idempotencyKey: "write-1",
      }),
    ).toEqual({
      ok: true,
      status: 200,
      data: confirmed,
    });
    await expectModelRequest(sent(), {
      method: "PATCH",
      path: "my%20slider",
      key: "write-1",
      body: write,
    });
  });

  it("queues a model message without waiting for a runtime reply", async () => {
    const message = Protocol.ModelSendRequest.parse(
      readFixture("../experimental/model/fixtures/send-request.json"),
    );
    const { notebook, sent } = connect(
      () => new Response(null, { status: 202 }),
    );
    expect(
      await notebook.sendModelMessage("counter-1", message, {
        idempotencyKey: "read",
      }),
    ).toEqual({
      ok: true,
      status: 202,
      data: undefined,
    });
    await expectModelRequest(sent(), {
      method: "POST",
      path: "counter-1/messages",
      key: "read",
      body: message,
    });
  });

  it("validates large model buffers without exhausting the stack", () => {
    expect(
      Protocol.Base64Buffer.safeParse("A".repeat(4 * 1024 * 1024)).success,
    ).toBe(true);
    for (const buffer of ["AQI!", "A=Q=", "AQI"]) {
      expect(Protocol.Base64Buffer.safeParse(buffer).success).toBe(false);
    }
  });

  it("rejects non-JSON event data before sending it", async () => {
    const { notebook, fetch } = connect(
      () => new Response(null, { status: 204 }),
    );
    const json = z.json();
    expectTypeOf<Parameters<typeof notebook.emit>[0]["data"]>().toEqualTypeOf<
      z.input<typeof json>
    >();
    await expect(
      notebook.emit({ type: "example.message", data: [Number.NaN] }),
    ).rejects.toBeInstanceOf(z.ZodError);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("emits a custom event over HTTP without a response body", async () => {
    const { notebook, sent } = connect(
      () => new Response(null, { status: 204 }),
    );
    const event = { type: "example.message", data: { text: "hello" } };

    expect(await notebook.emit(event, { idempotencyKey: "emit-1" })).toEqual({
      ok: true,
      status: 204,
      data: undefined,
    });
    const request = sent();
    expect(request.method).toBe("POST");
    expect(request.url).toBe(
      "http://127.0.0.1:2718/api/marimo/v1/notebooks/n1/emit",
    );
    expect(request.headers.get("Idempotency-Key")).toBe("emit-1");
    expect(await request.json()).toEqual(event);
  });

  it("narrows a failed edit by its problem type", async () => {
    const problem = readFixture("problems/precondition-failed.json");
    const { notebook } = connect(() =>
      json(412, problem, "application/problem+json"),
    );
    const result = await notebook.edit([]);
    if (
      result.ok ||
      result.problem.type !== "urn:marimo:problem:precondition-failed"
    ) {
      throw new Error("Expected a failed precondition");
    }
    expectTypeOf(
      result.problem.document,
    ).toEqualTypeOf<Protocol.DocumentOutput>();
    expectTypeOf(
      result.problem.cell,
    ).toEqualTypeOf<Protocol.CellOutput | null>();
    expectTypeOf(result.problem.index).toEqualTypeOf<number>();
    expectTypeOf(result.problem.status).toEqualTypeOf<412>();
    expect(result.problem).toEqual(problem);
    expectTypeOf<
      Extract<
        ProblemOf<"notebook.delete">,
        { type: "urn:marimo:problem:precondition-failed" }
      >
    >().toEqualTypeOf<never>();
  });

  it.each(["index", "cell", "document"])(
    "rejects a known problem missing %s",
    async (field) => {
      const problem = Protocol.PreconditionFailedProblem.parse(
        readFixture("problems/precondition-failed.json"),
      );
      const incomplete = Object.fromEntries(
        Object.entries(problem).filter(([key]) => key !== field),
      );
      const { notebook } = connect(() =>
        json(412, incomplete, "application/problem+json"),
      );
      await expect(notebook.edit([])).rejects.toBeInstanceOf(z.ZodError);
      await expect(
        over(() => ({ status: 412, body: incomplete })).notebook.edit([]),
      ).rejects.toBeInstanceOf(z.ZodError);
    },
  );

  it("keeps future problem types separate from known variants", async () => {
    const problem = {
      type: "urn:example:quota",
      status: 429,
      title: "Quota exceeded",
      detail: "Retry later",
    };
    const { notebook } = connect(() =>
      json(429, problem, "application/problem+json"),
    );
    const expected = {
      ok: false,
      status: 429,
      problem: {
        type: "unknown",
        uri: problem.type,
        status: 429,
        title: problem.title,
        detail: problem.detail,
      },
    };
    expect(await notebook.edit([])).toEqual(expected);
    expect(
      await over(() => ({ status: 429, body: problem })).notebook.edit([]),
    ).toEqual(expected);
  });

  it("rejects a defined problem that the operation does not declare", async () => {
    const problem = readFixture("problems/precondition-failed.json");
    const { notebook } = connect(() =>
      json(412, problem, "application/problem+json"),
    );
    await expect(notebook.delete()).rejects.toThrow("Unexpected problem");
  });

  it("rejects a problem whose status disagrees with the response", async () => {
    const problem = readFixture("problems/precondition-failed.json");
    const { notebook } = connect(() =>
      json(409, problem, "application/problem+json"),
    );
    await expect(notebook.edit([])).rejects.toThrow(
      "does not match HTTP status",
    );
  });

  it("sends an edit below the notebook's URL and returns the validated response", async () => {
    const response = readFixture("edit-response.json");
    const { notebook, sent } = connect(() => json(200, response));
    const { changes } = readFixture("edit.json") as Protocol.EditRequest;

    const result = await notebook.edit(changes);

    expect(result).toEqual({ ok: true, status: 200, data: response });
    const request = sent();
    expect(request.method).toBe("POST");
    expect(request.url).toBe(
      "http://127.0.0.1:2718/api/marimo/v1/notebooks/n1/edits",
    );
    expect(request.headers.get("Authorization")).toBe("Bearer secret");
    expect(request.headers.get("Idempotency-Key")).toMatch(/^[\da-f-]{36}$/);
    expect(await request.json()).toEqual({ changes });
  });

  it("addresses an input and preserves its reply key and empty answer", async () => {
    const response = readFixture("input-reply-response.json");
    const { notebook, sent } = connect(() => json(200, response));

    expect(
      await notebook.input(
        "i/1",
        { value: "" },
        {
          idempotencyKey: "reply-1",
        },
      ),
    ).toEqual({ ok: true, status: 200, data: response });
    const request = sent();
    expect(request.method).toBe("POST");
    expect(request.url).toBe(
      "http://127.0.0.1:2718/api/marimo/v1/notebooks/n1/runtime/inputs/i%2F1/reply",
    );
    expect(request.headers.get("Idempotency-Key")).toBe("reply-1");
    expect(await request.json()).toEqual({ value: "" });
  });

  it("keeps the notebook URL's query string and ignores a trailing slash", async () => {
    const problem = readFixture("problems/not-found.json");
    const { notebook, fetch } = connect(
      () => json(404, problem, "application/problem+json"),
      "http://localhost/api/marimo/v1/notebooks/n1/?session_id=s1",
    );
    await notebook.delete();
    await notebook.interrupt();
    expect(fetch.mock.calls.map(([url]) => String(url))).toMatchInlineSnapshot(`
      [
        "http://localhost/api/marimo/v1/notebooks/n1?session_id=s1",
        "http://localhost/api/marimo/v1/notebooks/n1/runtime/interrupt?session_id=s1",
      ]
    `);
  });

  it("accepts problems and reads their media type without regard to case", async () => {
    const problem = readFixture("problems/not-found.json");
    const { notebook, sent } = connect(() =>
      json(404, problem, "Application/Problem+JSON; charset=utf-8"),
    );
    expect(await notebook.open()).toEqual({ ok: false, status: 404, problem });
    expect(sent().headers.get("Accept")).toBe(
      "application/json, application/problem+json",
    );
  });

  it.each(["", ".", ".."])(
    "rejects the run id %j before sending",
    async (runId) => {
      const { notebook, fetch } = connect(() => json(202, {}));
      await expect(notebook.cancel({ runId })).rejects.toThrow("valid run_id");
      expect(fetch).not.toHaveBeenCalled();
    },
  );

  it("interrupts without a body and returns the runtime acknowledgement", async () => {
    const receipt = readFixture("interrupt-runtime-response.json");
    const { notebook, sent } = connect(() => json(202, receipt));

    expect(await notebook.interrupt({ idempotencyKey: "interrupt-1" })).toEqual(
      {
        ok: true,
        status: 202,
        data: receipt,
      },
    );
    const request = sent();
    expect(request.method).toBe("POST");
    expect(request.url).toBe(
      "http://127.0.0.1:2718/api/marimo/v1/notebooks/n1/runtime/interrupt",
    );
    expect(request.headers.get("Idempotency-Key")).toBe("interrupt-1");
    expect(request.body).toBeNull();
  });

  it("cancels a run by id and returns its record", async () => {
    const run: Protocol.Run = {
      id: "r/1",
      notebook_id: "n1",
      runtime_id: "rt-1",
      origin: { kind: "code", code: "pass" },
      created_at: "2026-10-01T09:20:00Z",
      state: { status: "running", started_at: "2026-10-01T09:20:01Z" },
    };
    const { notebook, sent } = connect(() => json(202, run));
    expect(
      await notebook.cancel({ runId: run.id, idempotencyKey: "cancel-1" }),
    ).toEqual({ ok: true, status: 202, data: run });
    const request = sent();
    expect(request.method).toBe("DELETE");
    expect(request.url).toBe(
      "http://127.0.0.1:2718/api/marimo/v1/notebooks/n1/runtime/runs/r%2F1",
    );
    expect(request.headers.get("Idempotency-Key")).toBe("cancel-1");
    expect(request.body).toBeNull();
  });

  it("keeps its URL when a caller changes the copy it reads", async () => {
    const { notebook, fetch } = connect(
      () => new Response(null, { status: 204 }),
    );
    notebook.url.host = "attacker.example";
    await notebook.delete();
    expect(String(fetch.mock.calls[0][0])).toBe(
      "http://127.0.0.1:2718/api/marimo/v1/notebooks/n1",
    );
  });

  it("makes idempotency keys outside secure contexts", async () => {
    const { getRandomValues } = globalThis.crypto;
    vi.stubGlobal("crypto", {
      getRandomValues: getRandomValues.bind(globalThis.crypto),
    });
    const { notebook, sent } = connect(() => json(202, {}));
    await notebook.stop().catch(() => undefined);
    expect(sent().headers.get("Idempotency-Key")).toMatch(
      /^[\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/,
    );
  });

  it.each([
    ["conflict", 409],
    ["precondition-failed", 412],
  ] as const)("returns a %s problem as a value", async (name, status) => {
    const problem = readFixture(`problems/${name}.json`);
    const { notebook } = connect(() =>
      json(status, problem, "application/problem+json"),
    );
    expect(await notebook.edit([])).toEqual({ ok: false, status, problem });
  });

  it("sends preconditions, decisions, and the caller's idempotency key", async () => {
    const { notebook, sent } = connect(() =>
      json(200, readFixture("edit-response.json")),
    );
    await notebook.save({
      ifMatch: "etag-1",
      decisions: { environment: "keep" },
      idempotencyKey: "retry-1",
    });
    const request = sent();
    expect(request.url).toBe(
      "http://127.0.0.1:2718/api/marimo/v1/notebooks/n1/save",
    );
    expect(request.headers.get("If-Match")).toBe("etag-1");
    expect(request.headers.get("Idempotency-Key")).toBe("retry-1");
    expect(await request.json()).toEqual({
      decisions: { environment: "keep" },
    });
  });

  it("accepts empty responses", async () => {
    const { notebook } = connect(() => new Response(null, { status: 204 }));
    expect(await notebook.delete()).toEqual({
      ok: true,
      status: 204,
      data: undefined,
    });
  });

  it.each(["run", "execute"] as const)(
    "%s submits its payload with request options",
    async (method) => {
      const cells = [{ id: "c1", etag: "etag-1" }];
      const code = "print('hi')";
      const run: Protocol.Run = {
        id: "run-1",
        notebook_id: "n1",
        runtime_id: "rt-1",
        origin:
          method === "run"
            ? { kind: "cells", cell_ids: ["c1"] }
            : { kind: "code", code },
        created_at: "2026-10-01T09:20:00Z",
        state: { status: "queued" },
      };
      const { notebook, sent } = connect(() => json(202, run));
      const controller = new AbortController();
      const options = { signal: controller.signal, idempotencyKey: "run-key" };
      const result =
        method === "run"
          ? await notebook.run({ cells, ...options })
          : await notebook.execute({ code, ...options });

      expect(result).toEqual({ ok: true, status: 202, data: run });
      const request = sent();
      expect(request.method).toBe("POST");
      expect(request.url).toBe(
        `http://127.0.0.1:2718/api/marimo/v1/notebooks/n1/runtime/${method === "run" ? "runs" : "execute"}`,
      );
      expect(request.headers.get("Idempotency-Key")).toBe("run-key");
      expect(await request.json()).toEqual(
        method === "run" ? { cells } : { code },
      );
      controller.abort();
      expect(request.signal.aborted).toBe(true);
    },
  );

  it("validates requests before sending them", async () => {
    const { notebook, fetch } = connect(() => json(202, {}));
    await expect(notebook.run({ cells: [] })).rejects.toBeInstanceOf(
      z.ZodError,
    );
    expect(fetch).not.toHaveBeenCalled();
  });

  it("throws on answers the protocol does not describe", async () => {
    const { notebook } = connect(() => json(200, { unexpected: true }));
    await expect(notebook.open()).rejects.toBeInstanceOf(z.ZodError);
    const html = connect(() => new Response("<html>", { status: 502 }));
    await expect(html.notebook.open()).rejects.toThrow(
      "Unexpected 502 response to notebook.open",
    );
  });

  it("has a method for each request below a notebook", () => {
    // A new operation below a notebook fails this until it has a method.
    expectTypeOf({
      "notebook.update": "update",
      "notebook.delete": "delete",
      "notebook.open": "open",
      "notebook.edit": "edit",
      "notebook.emit": "emit",
      "model.write": "writeModel",
      "model.call": "model",
      "model.send": "sendModelMessage",
      "notebook.save": "save",
      "runtime.start": "start",
      "runtime.stop": "stop",
      "runtime.restart": "restart",
      "runtime.run": "run",
      "runtime.execute": "execute",
      "input.reply": "input",
      "runtime.interrupt": "interrupt",
      "runtime.cancel": "cancel",
    } as const).toExtend<Record<NotebookOperationId, keyof NotebookClient>>();
  });
});

/** A notebook client whose calls `reply` answers. */
function over(reply: (call: unstable_NotebookCall) => unknown) {
  const send = vi.fn(async (call: unstable_NotebookCall) => reply(call));
  const notebook = NotebookClient.unstable_over(send, { notebookId: "n1" });
  return { notebook, send };
}

describe("NotebookClient.unstable_over", () => {
  it("preserves a JSON null result on the call transport", async () => {
    const { notebook } = over(() => ({ status: 200, body: null }));
    const widget = notebook.model(
      { id: "widget", contract: "test", config: {}, state: {} },
      {
        id: "test",
        config: z.object({}),
        state: z.object({}),
        rpcs: { clear: { args: z.object({}), result: z.null() } },
      },
    );
    expect(await widget.rpcs.clear({})).toBeNull();
  });

  it("decodes a bodyless emit reply on the call transport", async () => {
    const { notebook } = over(() => ({ status: 204, body: null }));
    const event = { type: "example.message", data: null };

    expect(await notebook.emit(event, { idempotencyKey: "emit-1" })).toEqual({
      ok: true,
      status: 204,
      data: undefined,
    });
  });

  it("sends each method as its call", async () => {
    const response = readFixture("edit-response.json");
    const { notebook, send } = over(() => ({ status: 200, body: response }));
    const { changes } = readFixture("edit.json") as Protocol.EditRequest;

    expect(await notebook.edit(changes)).toEqual({
      ok: true,
      status: 200,
      data: response,
    });
    expect(send).toHaveBeenLastCalledWith({
      operation: "notebook.edit",
      params: { notebook_id: "n1" },
      headers: { "idempotency-key": expect.stringMatching(/^[\da-f-]{36}$/) },
      body: { changes },
    });

    await notebook.save({
      ifMatch: "etag-1",
      decisions: { environment: "keep" },
      idempotencyKey: "retry-1",
    });
    expect(send).toHaveBeenLastCalledWith({
      operation: "notebook.save",
      params: { notebook_id: "n1" },
      headers: { "idempotency-key": "retry-1", "if-match": "etag-1" },
      body: { decisions: { environment: "keep" } },
    });
  });

  it("names every path parameter and returns problems as values", async () => {
    const problem = {
      type: "urn:marimo:problem:not-found",
      title: "Not found",
      status: 404,
    };
    const { notebook, send } = over(() => ({ status: 404, body: problem }));
    expect(await notebook.cancel({ runId: "r1", idempotencyKey: "k" })).toEqual(
      {
        ok: false,
        status: 404,
        problem,
      },
    );
    expect(send).toHaveBeenCalledWith({
      operation: "runtime.cancel",
      params: { notebook_id: "n1", run_id: "r1" },
      headers: { "idempotency-key": "k" },
      body: undefined,
    });
  });

  it("throws on replies the protocol does not describe", async () => {
    await expect(over(() => ({})).notebook.open()).rejects.toBeInstanceOf(
      z.ZodError,
    );
    await expect(
      over(() => ({ status: 200, body: { unexpected: true } })).notebook.open(),
    ).rejects.toBeInstanceOf(z.ZodError);
  });

  it("stops waiting on abort without sending again", async () => {
    let answer!: (reply: unknown) => void;
    const { notebook, send } = over(
      () => new Promise((resolve) => (answer = resolve)),
    );
    const controller = new AbortController();
    const editing = notebook.edit([], { signal: controller.signal });
    controller.abort();
    await expect(editing).rejects.toBe(controller.signal.reason);
    answer({ status: 200, body: readFixture("edit-response.json") });
    await expect(notebook.edit([], { signal: controller.signal })).rejects.toBe(
      controller.signal.reason,
    );
    expect(send).toHaveBeenCalledOnce();
  });

  it("types each call from the operations table", () => {
    expectTypeOf<unstable_NotebookCall["operation"]>().toEqualTypeOf<
      OperationsBelow<"/notebooks/{notebook_id}"> | ExtensionId
    >();
    expectTypeOf<
      unstable_NotebookCall<"runtime.interrupt">["params"]
    >().toEqualTypeOf<{
      readonly notebook_id: string;
    }>();
    expectTypeOf<
      unstable_NotebookCall<"runtime.interrupt">["body"]
    >().toEqualTypeOf<undefined>();
    expectTypeOf<
      unstable_NotebookCall<"runtime.cancel">["params"]
    >().toEqualTypeOf<{
      readonly notebook_id: string;
      readonly run_id: string;
    }>();
    expectTypeOf<
      unstable_NotebookCall<"runtime.cancel">["body"]
    >().toEqualTypeOf<undefined>();
    expectTypeOf<unstable_NotebookCall<"notebook.save">["headers"]>().toExtend<{
      readonly "idempotency-key": string;
      readonly "if-match"?: string;
    }>();
    expectTypeOf<
      unstable_NotebookCall<"runtime.stop">["body"]
    >().toEqualTypeOf<undefined>();
    expectTypeOf(over(() => ({})).notebook).not.toHaveProperty("url");
  });
});
