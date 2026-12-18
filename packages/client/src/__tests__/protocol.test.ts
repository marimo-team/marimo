/* Copyright 2026 Marimo. All rights reserved. */

import NodeFs from "node:fs";
import NodeUrl from "node:url";
import { describe, expect, expectTypeOf, it } from "vitest";
import * as Protocol from "../protocol.ts";

const fixtures = new NodeUrl.URL(
  "../../../../protocols/host/fixtures/",
  import.meta.url,
);

function readFixture(name: string): unknown {
  return JSON.parse(
    NodeFs.readFileSync(new NodeUrl.URL(name, fixtures), "utf8"),
  );
}

const records = {
  "record.json": Protocol.HostRecord,
  "cell.json": Protocol.Cell,
  "cell-withheld.json": Protocol.Cell,
  "../experimental/analysis/fixtures/analysis.json": Protocol.Analysis,
  "../experimental/analysis/fixtures/diagnostic.json": Protocol.CellDiagnostic,
  "edit.json": Protocol.EditRequest,
  "stale-edit-request.json": Protocol.EditRequest,
  "edit-response.json": Protocol.EditResponse,
  "execution-restored.json": Protocol.Execution,
  "execute-request.json": Protocol.ExecuteRequest,
  "run-cells-request.json": Protocol.RunRequest,
  "input-reply-request.json": Protocol.InputReplyRequest,
  "input-reply-response.json": Protocol.Input,
  "interrupt-runtime-response.json": Protocol.Runtime,
};

describe("host protocol fixtures", () => {
  it.each(Object.entries(records))("parses %s unchanged", (name, schema) => {
    const input = readFixture(name);
    const original = structuredClone(input);
    expect(schema.parse(input)).toEqual(original);
    expect(input).toEqual(original);
  });

  it.each(NodeFs.readdirSync(new NodeUrl.URL("problems/", fixtures)))(
    "parses problem %s",
    (name) => {
      const input = readFixture(`problems/${name}`);
      expect(Protocol.Problem.parse(input)).toEqual(input);
    },
  );

  it.each([
    ...NodeFs.readdirSync(fixtures).filter((name) => name.endsWith(".sse")),
    "../experimental/analysis/fixtures/notebook-events.sse",
  ])("parses events in %s unchanged", (name) => {
    const stream = NodeFs.readFileSync(new NodeUrl.URL(name, fixtures), "utf8");
    let count = 0;
    for (const frame of stream.split(/\r?\n\r?\n/)) {
      const event = /^event: (.+)$/m.exec(frame)?.[1];
      if (!event && !/^data:/m.test(frame)) {
        continue;
      }
      const data = frame
        .split(/\r?\n/)
        .filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).trimStart())
        .join("\n");
      const id = /^id: (.+)$/m.exec(frame)?.[1];
      const payload: unknown = JSON.parse(data);
      const input = { event, data: payload, ...(id ? { id } : {}) };
      const original = structuredClone(input);
      expect(Protocol.Event.parse(input)).toEqual(original);
      expect(input).toEqual(original);
      count += 1;
    }
    expect(count).toBeGreaterThan(0);
  });
});

describe("host protocol bindings", () => {
  it("accepts only JSON values in model records and updates", () => {
    const state = { value: undefined };
    const model = { id: "m", contract: "slider", config: {}, state: {} };
    expect(Protocol.Model.safeParse({ ...model, config: state }).success).toBe(
      false,
    );
    expect(Protocol.Model.safeParse({ ...model, state }).success).toBe(false);
    expect(
      Protocol.ModelUpdate.safeParse({ id: "m", outcome: "applied", state })
        .success,
    ).toBe(false);
  });

  it("keeps the shared removal decoder compatible with string IDs", () => {
    const input: Protocol.RemovedMessage = { id: "" };
    const removed = Protocol.RemovedMessage.parse(input);
    expect(removed).toEqual(input);
    expectTypeOf(removed).toEqualTypeOf<Protocol.RemovedMessageOutput>();
    expectTypeOf(removed.id).toEqualTypeOf<string>();
  });

  it("brands parsed cell IDs and accepts string IDs in requests", () => {
    const cell = Protocol.Cell.parse(readFixture("cell.json"));
    expectTypeOf<"CellId">().not.toExtend<keyof typeof Protocol>();
    expectTypeOf<
      Protocol.CellRemovedEventOutput["data"]["id"]
    >().toEqualTypeOf<Protocol.CellId>();
    expectTypeOf(cell.id).toEqualTypeOf<Protocol.CellId>();
    expectTypeOf<
      Protocol.DocumentOutput["order"][number]
    >().toEqualTypeOf<Protocol.CellId>();
    expectTypeOf<string>().not.toExtend<Protocol.CellId>();
    expectTypeOf<Protocol.RequestedCell["id"]>().toEqualTypeOf<string>();
  });

  it("decodes breakpoint keys as cell IDs", () => {
    const set = Protocol.Breakpoints.parse({
      cells: { a: [1, 3] },
    });
    expectTypeOf<keyof typeof set.cells>().toEqualTypeOf<Protocol.CellId>();
    expect(set.cells).toEqual({ a: [1, 3] });
    expect(
      Protocol.ReplaceBreakpointsRequest.safeParse({ cells: { a: [0] } })
        .success,
    ).toBe(false);
  });

  it("decodes the same run ID on records and removal events", () => {
    const removed = Protocol.RunRemovedEvent.parse({
      event: "run.removed",
      data: { id: "r1" },
    });
    expectTypeOf(removed.data.id).toEqualTypeOf<Protocol.RunId>();
    expectTypeOf<Protocol.RunOutput["id"]>().toEqualTypeOf<Protocol.RunId>();
    expectTypeOf<
      Protocol.ExecutionOutput["run_id"]
    >().toEqualTypeOf<Protocol.RunId | null>();
    expectTypeOf<Protocol.CellId>().not.toExtend<Protocol.RunId>();
    expectTypeOf<string>().not.toExtend<Protocol.RunId>();
    expectTypeOf<"RunId">().not.toExtend<keyof typeof Protocol>();
  });

  it.each([
    ["precondition-failed", "index"],
    ["precondition-failed", "cell"],
    ["precondition-failed", "document"],
    ["decision-required", "decisions"],
  ])("requires %s's %s", (name, field) => {
    const problem = Protocol.Problem.parse(
      readFixture(`problems/${name}.json`),
    );
    const missing = Object.fromEntries(
      Object.entries(problem).filter(([key]) => key !== field),
    );
    expect(Protocol.Problem.safeParse(missing).success).toBe(false);
  });

  it("narrows problems by type with fixed statuses and required payloads", () => {
    const problem = Protocol.Problem.parse(
      readFixture("problems/precondition-failed.json"),
    );
    if (problem.type !== "urn:marimo:problem:precondition-failed") {
      throw new Error("Expected a precondition failure");
    }
    expectTypeOf(problem.document).toEqualTypeOf<Protocol.DocumentOutput>();
    expectTypeOf(problem.cell).toEqualTypeOf<Protocol.CellOutput | null>();
    expectTypeOf(problem.index).toEqualTypeOf<number>();
    expectTypeOf(problem.status).toEqualTypeOf<412>();
    expect(Protocol.Problem.parse({ ...problem, cell: null })).toEqual({
      ...problem,
      cell: null,
    });
    expect(
      Protocol.Problem.safeParse({ ...problem, status: 409 }).success,
    ).toBe(false);
    const decision = Protocol.Problem.parse(
      readFixture("problems/decision-required.json"),
    );
    if (decision.type !== "urn:marimo:problem:decision-required") {
      throw new Error("Expected a decision");
    }
    expectTypeOf(decision.decisions).toEqualTypeOf<Protocol.DecisionOutput[]>();
  });

  it("accepts additive fields and preserves arbitrary notebook settings", () => {
    const cell = Protocol.Cell.parse(readFixture("cell.json"));
    const input = {
      ...cell,
      future: { enabled: true },
      config: { ...cell.config, future: 42 },
    };
    const original = structuredClone(input);
    expect(Protocol.Cell.parse(input)).toEqual(cell);
    expect(input).toEqual(original);

    const { document } = Protocol.EditResponse.parse(
      readFixture("edit-response.json"),
    );
    const configured = {
      ...document,
      app_config: { extension: { values: [1, null, false] } },
    };
    expect(Protocol.Document.parse(configured)).toEqual(configured);
  });

  it("requires source in edits while allowing withheld source in records", () => {
    expectTypeOf<Protocol.Cell["code"]>().toEqualTypeOf<string | null>();
    expectTypeOf<Protocol.CellInput["code"]>().toEqualTypeOf<string>();
    const cell = Protocol.Cell.parse(readFixture("cell.json"));
    const { code, ...missing } = cell;
    expect(Protocol.Cell.safeParse(missing).success).toBe(false);
    expect(Protocol.Cell.parse({ ...cell, code: "" }).code).toBe("");
    for (const input of [{ id: cell.id }, { id: cell.id, code: null }]) {
      expect(Protocol.CellInput.safeParse(input).success).toBe(false);
    }
    expect(Protocol.CellInput.parse({ id: cell.id, code }).code).toBe(code);
    expect(Protocol.CellInput.parse({ id: cell.id, code: "" }).code).toBe("");
  });

  it("applies the defaults declared for cell inputs", () => {
    expect(
      Protocol.CellInput.parse({ id: "c3", code: "x = 1", config: {} }),
    ).toEqual({
      id: "c3",
      code: "x = 1",
      name: "_",
      config: {
        column: null,
        disabled: false,
        hide_code: false,
        expand_output: false,
      },
    });
  });

  it.each(["run_id", "runtime_id", "caused_by_id"] as const)(
    "requires the nullable execution field %s",
    (field) => {
      const execution = Protocol.Execution.parse(
        readFixture("execution-restored.json"),
      );
      const missing = Object.fromEntries(
        Object.entries(execution).filter(([key]) => key !== field),
      );
      expect(Protocol.Execution.safeParse(missing).success).toBe(false);
      expect(
        Protocol.Execution.safeParse({ ...execution, [field]: null }).success,
      ).toBe(true);
    },
  );

  it("preserves snapshot metadata omissions and validates live timestamps", () => {
    const cell = Protocol.Cell.parse(readFixture("cell.json"));
    expect(Protocol.CellMessage.parse({ cell })).toEqual({ cell });
    const message = { cell, time: "2026-01-01T12:00:00+05:30" };
    expect(Protocol.CellMessage.parse(message)).toEqual(message);
    for (const time of [
      null,
      "yesterday",
      "2026-02-30T12:00:00Z",
      "2026-01-01T12:00:00",
    ]) {
      expect(Protocol.CellMessage.safeParse({ cell, time }).success).toBe(
        false,
      );
    }
  });

  it("rejects invalid cell fields without coercing their values", () => {
    const cell = Protocol.Cell.parse(readFixture("cell.json"));
    for (const patch of [
      { id: "" },
      { code: 42 },
      { etag: 42 },
      { version: "2" },
      { version: 0 },
      { version: 1.5 },
      { config: { ...cell.config, disabled: "false" } },
    ]) {
      expect(Protocol.Cell.safeParse({ ...cell, ...patch }).success).toBe(
        false,
      );
    }
    const result = Protocol.Cell.safeParse({ ...cell, code: 42 });
    expect(result.success).toBe(false);
    if (result.success) {
      throw new Error("Expected an invalid cell");
    }
    expect(result.error.issues).toEqual([
      expect.objectContaining({ path: ["code"], code: "invalid_union" }),
    ]);
  });

  it("requires the fields of the selected change kind", () => {
    const change = { kind: "delete_cell", id: "c3", base_etag: "*" };
    expect(Protocol.Change.parse(change)).toEqual(change);
    expect(
      Protocol.Change.safeParse({ kind: "delete_cell", id: "c3" }).success,
    ).toBe(false);
    expect(
      Protocol.Change.safeParse({ ...change, kind: "unknown" }).success,
    ).toBe(false);
  });

  it("requires custom payloads while allowing any JSON value", () => {
    for (const data of [
      null,
      false,
      42,
      "text",
      { nested: [1, null, false] },
    ]) {
      const custom = { type: "example.event", data };
      expect(Protocol.Custom.parse(custom)).toEqual(custom);
    }
    expect(Protocol.Custom.safeParse({ type: "example.event" }).success).toBe(
      false,
    );
  });
});

const requestCases: {
  name: string;
  schema: "RunRequest" | "ExecuteRequest";
  valid: boolean;
  body: unknown;
}[] = JSON.parse(
  NodeFs.readFileSync(
    new NodeUrl.URL("../conformance/cases/execution-requests.json", fixtures),
    "utf8",
  ),
);
it.each(requestCases)("validates $schema: $name", ({ schema, body, valid }) => {
  expect(Protocol[schema].safeParse(body).success).toBe(valid);
});

it("separates cell runs from scratch execution", () => {
  expectTypeOf<{
    cells: Protocol.RequestedCell[];
  }>().toExtend<Protocol.RunRequest>();
  expectTypeOf<{ code: string }>().toExtend<Protocol.ExecuteRequest>();
  expectTypeOf<{ code: string }>().not.toExtend<Protocol.RunRequest>();
  expectTypeOf<{
    cells: Protocol.RequestedCell[];
  }>().not.toExtend<Protocol.ExecuteRequest>();
});
