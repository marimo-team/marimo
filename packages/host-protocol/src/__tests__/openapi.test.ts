/* Copyright 2026 Marimo. All rights reserved. */

import { Schema } from "effect";
import { type HttpApiClient, HttpApiEndpoint, OpenApi } from "effect/http-api";
import { expect, expectTypeOf, it } from "vitest";
import {
  Host as ExperimentalHost,
  Schemas as ExperimentalSchemas,
} from "../experimental.ts";
import analysis from "../experimental/features/analysis.ts";
import * as Host from "../Host.ts";
import * as P from "../api/Parameters.ts";
import * as S from "../Schemas.ts";
import { makeHostContract } from "../contract.ts";
import { defineFeature } from "../experimental/defineFeature.ts";
import { defineHostExtension } from "../marimo/defineHostExtension.ts";
import { notebookTags } from "./notebook-tags.ts";

const { referencePolicy } = Host;
const stable = OpenApi.fromApi(Host.Api, { referencePolicy });
const experimental = OpenApi.fromApi(ExperimentalHost.Api, { referencePolicy });
const schemas = stable.components.schemas;

it("exports a strict Base64 pattern safe for large binary widget values", () => {
  const source = experimental.components.schemas.Base64Buffer.pattern;
  if (typeof source !== "string") {
    throw new Error("Missing Base64 pattern");
  }
  const pattern = new RegExp(source);
  const validate = Schema.is(ExperimentalSchemas.ModelWriteRequest);
  for (const [buffer, valid] of [
    ["A".repeat(16 * 1024 * 1024), true],
    ["AQI=", true],
    ["AQ==", true],
    ["AQI", false],
    ["A=Q=", false],
    ["AQI!", false],
    ["AQI=\n", false],
  ] as const) {
    expect(pattern.test(buffer)).toBe(valid);
    expect(validate({ state: {}, buffers: [buffer] })).toBe(valid);
  }
});

it("closes request bodies and keeps other objects open", () => {
  const closed = Object.entries(schemas)
    .filter(([, schema]) => schema.additionalProperties === false)
    .map(([name]) => name);
  expect(closed.toSorted()).toEqual([
    "CellConfigInput",
    "CellInput",
    "CreateCell",
    "CreateNotebookRequest",
    "DeleteCell",
    "EditRequest",
    "ExecuteRequest",
    "InputReplyRequest",
    "ReplaceCell",
    "RequestedCell",
    "RunRequest",
    "SaveRequest",
    "SetOrder",
    "StartRuntimeRequest",
    "UpdateNotebookRequest",
  ]);
  expect(schemas.ReadyEvent.properties).toMatchObject({
    data: { type: "object", additionalProperties: false },
  });
});

it("defines broadcast emission without closing custom events to future fields", () => {
  const path = "/notebooks/{notebook_id}/emit";
  expect(stable.paths).not.toHaveProperty(path);
  expect(schemas).not.toHaveProperty("EmitRequest");
  expect(experimental.paths[path]?.post?.operationId).toBe("notebook.emit");
  expect(experimental.components.schemas.EmitRequest.additionalProperties).toBe(
    false,
  );
  expect(
    experimental.components.schemas.Custom.additionalProperties,
  ).toBeUndefined();
});

it("exposes model writes only on the experimental API", () => {
  const path = "/notebooks/{notebook_id}/models/{model_id}";
  expect(stable.paths).not.toHaveProperty(path);
  expect(experimental.paths[path]?.patch?.operationId).toBe("model.write");
  expect(
    experimental.components.schemas.ModelWriteRequest.additionalProperties,
  ).toBe(false);
});

it("exposes private JSON results only on the experimental API", () => {
  const path = "/notebooks/{notebook_id}/models/{model_id}/calls/{function}";
  expect(stable.paths).not.toHaveProperty(path);
  const call = experimental.paths[path]?.post;
  expect(call?.operationId).toBe("model.call");
  expect(call?.responses[200]).toMatchObject({
    content: {
      "application/json": {
        schema: { $ref: "#/components/schemas/JsonValue" },
      },
    },
  });
});

it("acknowledges model messages without a response body", () => {
  const path = "/notebooks/{notebook_id}/models/{model_id}/messages";
  expect(stable.paths).not.toHaveProperty(path);
  const send = experimental.paths[path]?.post;
  expect(send?.operationId).toBe("model.send");
  expect(send?.responses[202]).toBeDefined();
  expect(send?.responses[202]).not.toHaveProperty("content");
});

it("puts descriptions beside their schemas and names each problem", () => {
  expect(JSON.stringify(stable)).not.toContain('"allOf"');
  expect(
    Object.keys(schemas).filter((name) => name.endsWith("Encoded")),
  ).toEqual([]);
  expect(schemas.NotFoundProblem.required).toEqual(
    expect.arrayContaining(["type", "status", "title"]),
  );
  expect(schemas.NotFoundProblem.properties).toMatchObject({
    status: { type: "integer", enum: [404], default: 404 },
    title: { type: "string", default: "Not found" },
  });
  for (const [name, schema] of Object.entries(schemas)) {
    if (
      !name.endsWith("Problem") ||
      name === "Problem" ||
      name === "UnknownProblem"
    ) {
      continue;
    }
    expect(schema.properties).toMatchObject({
      status: { type: "integer", default: expect.any(Number) },
      title: { type: "string", default: expect.any(String) },
    });
  }
});

it("lists the problems each route can answer with", () => {
  const save = stable.paths["/notebooks/{notebook_id}/save"].post;
  expect(
    save?.responses[412]?.content?.["application/problem+json"]?.schema,
  ).toEqual({ $ref: "#/components/schemas/PreconditionFailedProblem" });
  expect(save?.security).toEqual([{ hostToken: [] }]);
});

it("adds experimental features without changing the stable protocol", () => {
  expect(experimental.paths).toMatchObject(stable.paths);
  const extended = experimental.components.schemas;
  const unions = ["Event", "CatalogStreamEvent", "NotebookStreamEvent"];
  for (const name of unions) {
    expect(extended[name].anyOf).toEqual(
      expect.arrayContaining(schemas[name].anyOf as unknown[]),
    );
  }
  expect(extended.ObjectKind.enum).toEqual(
    expect.arrayContaining(schemas.ObjectKind.enum as string[]),
  );
  for (const [name, schema] of Object.entries(schemas)) {
    if (unions.includes(name) || name === "ObjectKind") {
      continue;
    }
    expect(extended[name]).toEqual(schema);
  }
  expect(schemas).not.toHaveProperty("Analysis");
  expect(extended.ObjectKind.enum).toContain("analysis");
  expect(extended.NotebookStreamEvent.anyOf).toContainEqual({
    $ref: "#/components/schemas/AnalysisEvent",
  });
  expect(schemas).not.toHaveProperty("Model");
  expect(extended.ObjectKind.enum).toContain("model");
  expect(extended.ObjectKind.enum).not.toContain("model.patched");
  expect(extended.NotebookStreamEvent.anyOf).toEqual(
    expect.arrayContaining([
      { $ref: "#/components/schemas/ModelEvent" },
      { $ref: "#/components/schemas/ModelPatchedEvent" },
      { $ref: "#/components/schemas/ModelPostedEvent" },
      { $ref: "#/components/schemas/ModelRemovedEvent" },
    ]),
  );
});

it("rejects overlapping object events and ambiguous record adapters", () => {
  const [object] = analysis.objects;
  const withKind = (kind: string) =>
    defineFeature({ objects: [{ ...object, kind }] });
  expect(() => makeHostContract([analysis, analysis])).toThrow(
    "Duplicate event name: analysis",
  );
  expect(() => makeHostContract([withKind("project.removed")])).toThrow(
    "Duplicate event name: project.removed",
  );
  expect(() => makeHostContract([analysis, withKind("mirror")])).toThrow(
    "analysis and mirror share a payload schema",
  );
});

it("rejects endpoint names already used in the same group", () => {
  const preview = HttpApiEndpoint.get("preview", "/preview");
  const feature = defineFeature({ notebook: { endpoints: [preview] } });
  expect(() => makeHostContract([feature, feature])).toThrow(
    "Duplicate endpoint: Notebook.preview",
  );
  const events = HttpApiEndpoint.get("events", "/other");
  expect(() =>
    makeHostContract([defineFeature({ catalog: { endpoints: [events] } })]),
  ).toThrow("Duplicate endpoint: Host.events");
});

it("composes an endpoint-only feature alongside analysis", () => {
  const emit = HttpApiEndpoint.post("emit", "/notebooks/:notebook_id/emit", {
    params: P.notebook,
    payload: S.Custom,
  });
  const status = HttpApiEndpoint.get("status", "/status");
  const {
    Api,
    events: { NotebookStreamEvent },
  } = makeHostContract([
    analysis,
    defineFeature({
      catalog: { endpoints: [status] },
      notebook: { endpoints: [emit] },
    }),
  ]);

  type Client = HttpApiClient.ForApi<typeof Api>;
  type Request = Parameters<Client["Notebook"]["emit"]>[0];
  expectTypeOf<Request["payload"]>().toEqualTypeOf<typeof S.Custom.Type>();
  type AnalysisEvent = Extract<
    typeof NotebookStreamEvent.Type,
    { event: "analysis" }
  >;
  expectTypeOf<
    AnalysisEvent["data"]["analysis"]["notebook_id"]
  >().toEqualTypeOf<typeof S.NotebookId.Type>();

  const path = "/notebooks/{notebook_id}/emit";
  expect(Api.groups.Host.endpoints).toHaveProperty("status");
  expect(Api.groups.Notebook.endpoints).not.toHaveProperty("status");
  expect(
    OpenApi.fromApi(Api, { referencePolicy }).paths[path].post?.security,
  ).toEqual([{ hostToken: [] }]);
  expect(stable.paths).not.toHaveProperty(path);
});

it("scopes endpoint names to the extension that declares them", () => {
  const remove = HttpApiEndpoint.delete("delete", "/", { params: P.notebook });
  const extension = <const Name extends string>(name: Name) =>
    defineHostExtension({
      name: `marimo.${name}`,
      record: Schema.Struct({}).annotate({ identifier: name }),
      endpoints: [
        remove.annotate(
          OpenApi.Identifier,
          `notebook.extensions.${name}.delete`,
        ),
      ],
    });
  const { Api } = makeHostContract([extension("tags"), extension("notes")]);
  type Client = HttpApiClient.ForApi<typeof Api>;
  type Request = Parameters<Client["marimo.tags"]["delete"]>[0];
  expectTypeOf<Request["params"]>().toEqualTypeOf<typeof P.notebook.Type>();
  const { paths } = OpenApi.fromApi(Api, { referencePolicy });
  expect(paths["/notebooks/{notebook_id}"].delete?.operationId).toBe(
    "notebook.delete",
  );
  for (const name of ["tags", "notes"]) {
    expect(
      paths[`/extensions/marimo.${name}/notebooks/{notebook_id}`].delete,
    ).toMatchObject({
      operationId: `notebook.extensions.${name}.delete`,
      security: [{ hostToken: [] }],
    });
  }
});

it("carries an extension record only on the opted-in notebook stream", () => {
  const { Api } = makeHostContract([notebookTags]);
  const doc = OpenApi.fromApi(Api, { referencePolicy });
  const path = "/extensions/marimo.tags/notebooks/{notebook_id}";
  expect(doc.paths[path].put?.operationId).toBe(
    "notebook.extensions.tags.replace",
  );
  const event = { $ref: "#/components/schemas/MarimoTagsEvent" };
  expect(doc.components.schemas.NotebookStreamEvent.anyOf).toContainEqual(
    event,
  );
  expect(doc.components.schemas.CatalogStreamEvent.anyOf).not.toContainEqual(
    event,
  );
  for (const portable of [stable, experimental]) {
    expect(Object.keys(portable.paths)).not.toContainEqual(
      expect.stringMatching(/^\/extensions\/marimo\./),
    );
    expect(portable.components.schemas.ObjectKind.enum).not.toContainEqual(
      expect.stringMatching(/^marimo\./),
    );
  }
});
