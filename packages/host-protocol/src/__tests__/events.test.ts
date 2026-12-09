/* Copyright 2026 Marimo. All rights reserved. */

import { readFileSync } from "node:fs";
import { Schema } from "effect";
import { describe, expect, it } from "vitest";
import * as Host from "../Host.ts";
import * as Notebook from "../Notebook.ts";
import { Notebook as ExperimentalNotebook } from "../experimental.ts";

const fixtures = new URL("../../../../protocols/host/", import.meta.url);
const cell: unknown = JSON.parse(
  readFileSync(new URL("fixtures/cell.json", fixtures), "utf8"),
);
const analysis: unknown = JSON.parse(
  readFileSync(
    new URL("experimental/analysis/fixtures/analysis.json", fixtures),
    "utf8",
  ),
);
const analysisEvent = { event: "analysis", data: { analysis } };

describe("scoped events", () => {
  it.each([
    [{ event: "host", data: { host: { operations: [] } } }, true, false],
    [{ event: "project.removed", data: { id: "p" } }, true, false],
    [{ event: "cell", data: { cell } }, false, true],
    [{ event: "cell.removed", data: { id: "c" } }, false, true],
    [{ event: "notebook.removed", data: { id: "n" } }, true, true],
    [{ event: "ready", id: "1", data: {} }, true, true],
    [{ event: "reset", data: {} }, true, true],
    [{ event: "future", data: {} }, false, false],
    [analysisEvent, false, false],
  ])("decodes %j only in its scope", (event, catalog, notebook) => {
    expect(Schema.is(Host.StreamEvent)(event)).toBe(catalog);
    expect(Schema.is(Notebook.StreamEvent)(event)).toBe(notebook);
  });

  it("retains required cursors, empty control data, and custom timestamps", () => {
    const accepts = Schema.is(Notebook.StreamEvent);
    expect(accepts({ event: "ready", data: {} })).toBe(false);
    expect(accepts({ event: "ready", id: "", data: {} })).toBe(false);
    expect(
      accepts({ event: "ready", id: "1", data: { unexpected: true } }),
    ).toBe(false);
    const custom = { custom: { type: "example", data: null } };
    expect(accepts({ event: "custom", data: custom })).toBe(false);
    expect(
      accepts({
        event: "custom",
        data: { ...custom, time: "2026-01-01T00:00:00Z" },
      }),
    ).toBe(true);
  });

  it("opts into analysis without widening stable streams", () => {
    expect(Schema.is(Notebook.StreamEvent)(analysisEvent)).toBe(false);
    expect(Schema.is(Host.StreamEvent)(analysisEvent)).toBe(false);
    const decoded = Schema.decodeUnknownSync(ExperimentalNotebook.StreamEvent)(
      analysisEvent,
    );
    expect(
      Schema.encodeSync(ExperimentalNotebook.StreamEvent)(decoded),
    ).toEqual(analysisEvent);
    expect(
      Schema.is(ExperimentalNotebook.StreamEvent)({
        event: "analysis",
        data: {},
      }),
    ).toBe(false);
  });

  it("opts into models without widening stable streams", () => {
    const record = {
      id: "Hbol-x7Qa",
      contract: "marimo.ui.slider.v1",
      config: {},
      state: { value: 3 },
    };
    const update = { id: "Hbol-x7Qa", outcome: "applied", state: { value: 4 } };
    const time = "2026-01-01T00:00:00Z";
    const message = { id: "Hbol-x7Qa", payload: null };
    const request = { id: "Hbol-x7Qa" };
    const accepts = Schema.is(ExperimentalNotebook.StreamEvent);
    const events = [
      { event: "model", data: { model: record } },
      { event: "model.removed", data: { id: "Hbol-x7Qa" } },
      {
        event: "model.update.requested",
        data: {
          request: { ...request, state: { value: null, extra: [false, 0] } },
          request_id: "r1",
          time,
        },
      },
      {
        event: "model.send.requested",
        data: {
          request: {
            ...request,
            message: {
              contract: "marimo.custom.v1",
              content: { text: "ping" },
            },
            buffers: ["AAEC"],
          },
          request_id: "r2",
          time,
        },
      },
      { event: "model.update", data: { update, time } },
      { event: "model.message", data: { message, time } },
    ];
    for (const event of events) {
      expect(Schema.is(Notebook.StreamEvent)(event)).toBe(false);
      expect(Schema.is(Host.StreamEvent)(event)).toBe(false);
      expect(accepts(event)).toBe(true);
    }
    const rejected = [
      // An occurrence has no snapshot form, so it always has a time.
      { event: "model.update", data: { update } },
      { event: "model.update.requested", data: { request, time } },
      { event: "model.send.requested", data: { request, request_id: "r2" } },
      {
        event: "model.update",
        data: { update: { ...update, outcome: "merged" }, time },
      },
      {
        event: "model.update",
        data: { update: { id: "m", outcome: "failed" }, time },
      },
      { event: "model", data: { model: { ...record, id: "" } } },
      { event: "model.message", data: { message: { id: "m" }, time } },
    ];
    for (const event of rejected) {
      expect(accepts(event)).toBe(false);
    }
  });
});
