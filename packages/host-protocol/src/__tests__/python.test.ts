/* Copyright 2026 Marimo. All rights reserved. */

import { HttpApi, OpenApi } from "effect/http-api";
import { expect, it } from "vitest";
import * as Host from "../Host.ts";
import { calls } from "../../scripts/python/calls.ts";
import { events } from "../../scripts/python/events.ts";
import { models } from "../../scripts/python/models.ts";
import { extensionModule } from "../../scripts/python/extension.ts";
import { Host as ExperimentalHost } from "../experimental.ts";
import { notebookTags } from "./notebook-tags.ts";

const options = { command: "make codegen" };
const component = (name: string) => ({ $ref: `#/components/schemas/${name}` });
const written = (schemas: Record<string, unknown>) =>
  models({ components: { schemas } }, options);

it("generates distinct calls for multiple endpoints on a notebook extension", () => {
  const portable = OpenApi.fromApi(ExperimentalHost.Api, {
    referencePolicy: Host.referencePolicy,
  });
  const source = extensionModule(
    notebookTags,
    new Set(Object.keys(portable.components.schemas)),
    options.command,
  );
  expect(source).toContain("Call: TypeAlias = Replace.Call | Clear.Call");
  expect(source).toContain("async def replace(self, call: Replace.Call, /)");
  expect(source).toContain(
    "return protocol.api.answered(200, await handlers.clear(call))",
  );
  expect(source).toContain(
    'PATH: Final = "/extensions/marimo.tags/notebooks/{notebook_id}/{tag_set}/clear"',
  );
  expect(source).toContain("def event(record: NotebookTags, *, request_id");
  expect(source).toContain("notebook_id: protocol.NotebookId");
  expect(source).toContain("tag_set: TagSetId");
  expect(source).toContain(
    'tag_revision: TagRevision = msgspec.field(name="tag-revision")',
  );
  expect(source).toContain(
    "result.Result[NotebookTags, MutationProblem | StaleTagsProblem]",
  );
  expect(source).toContain("class StaleTagsProblem(Struct");
});

it("imports msgspec for fields with dotted wire names", () => {
  const source = written({
    Record: {
      type: "object",
      properties: { "marimo.tags": { type: "string" } },
      required: ["marimo.tags"],
    },
  });
  expect(source).toContain("\nimport msgspec\n");
  expect(source).toContain(
    'marimo_tags: str = msgspec.field(name="marimo.tags")',
  );
});

it("writes an object as a frozen struct with required fields first", () => {
  const source = written({
    Cell: {
      type: "object",
      properties: {
        name: { type: "string", default: "_" },
        code: { type: "string", description: "The source." },
        column: { anyOf: [{ type: "integer" }, { type: "null" }] },
        tags: { type: "array", items: { type: "string" } },
      },
      required: ["code"],
    },
  });
  expect(source).toContain(
    [
      "class Cell(Struct, frozen=True):",
      '    code: Annotated[str, Meta(description="The source.")]',
      "    column: int | UnsetType | None = UNSET",
      '    name: str | UnsetType = "_"',
      "    tags: tuple[str, ...] | UnsetType = UNSET",
    ].join("\n"),
  );
});

it("rejects unknown members only where the schema is closed", () => {
  const source = written({
    Request: {
      type: "object",
      properties: { code: { type: "string" } },
      required: ["code"],
      additionalProperties: false,
    },
  });
  expect(source).toContain(
    "class Request(Struct, frozen=True, forbid_unknown_fields=True):",
  );
});

it("tags the members of a union by the field that tells them apart", () => {
  const state = (status: string) => ({
    type: "object",
    properties: { status: { type: "string", enum: [status] } },
    required: ["status"],
  });
  const source = written({
    Ready: state("ready"),
    Ended: state("ended"),
    State: { anyOf: [component("Ready"), component("Ended")] },
  });
  expect(source).toContain(
    'class Ready(Struct, frozen=True, tag_field="status", tag="ready"):\n    pass',
  );
  // The union is defined after the structs it names.
  expect(source.indexOf("State: TypeAlias = Ready | Ended")).toBeGreaterThan(
    source.indexOf("class Ready"),
  );
});

it("refuses a union whose members no single field tells apart", () => {
  const plain = { type: "object", properties: { id: { type: "string" } } };
  expect(() =>
    written({
      A: plain,
      B: plain,
      Either: { anyOf: [component("A"), component("B")] },
    }),
  ).toThrow("Expected one field to tell A, B apart, found 0");
});

it("gives a problem its status and title as defaults", () => {
  const source = written({
    ConflictProblem: {
      type: "object",
      properties: {
        type: { type: "string", enum: ["urn:marimo:problem:conflict"] },
        status: { type: "integer", enum: [409], default: 409 },
        title: { type: "string", default: "Conflict" },
      },
      required: ["type", "status", "title"],
    },
  });
  expect(source).toContain(
    [
      "class ConflictProblem(Struct, frozen=True):",
      '    type: Literal["urn:marimo:problem:conflict"]',
      "    status: Literal[409] = 409",
      '    title: str = "Conflict"',
    ].join("\n"),
  );
});

it("keeps each kind of id distinct from a plain string", () => {
  const source = written({
    CellId: { type: "string", minLength: 1, description: "Identifies a cell." },
    Status: { type: "string", enum: ["ready", "ended"] },
    Timestamp: { type: "string", format: "date-time" },
  });
  expect(source).toContain('    CellId = NewType("CellId", str)');
  expect(source).toContain(
    'CellId = NewType("CellId", Annotated[str, Meta(description="Identifies a cell.", min_length=1)])',
  );
  expect(source).toContain('Status: TypeAlias = Literal["ready", "ended"]');
  expect(source).toContain("Timestamp: TypeAlias = datetime");
});

it("writes a described field type once when many structs repeat it", () => {
  const cause = { type: "string", description: "What caused it." };
  const note = { type: "string", description: "A note." };
  const message = (extra: Record<string, unknown> = {}) => ({
    type: "object",
    properties: { request_id: cause, ...extra },
  });
  const source = written({
    A: message({ note }),
    B: message({ note }),
    C: message(),
  });
  expect(source).toContain(
    '_RequestId: TypeAlias = Annotated[str, Meta(description="What caused it.")]',
  );
  expect(source).toContain(
    "class C(Struct, frozen=True):\n    request_id: _RequestId | UnsetType = UNSET",
  );
  // Two structs repeating a type is not worth a name.
  expect(source).toContain(
    'note: Annotated[str, Meta(description="A note.")] | UnsetType = UNSET',
  );
});

it("gives events that only wrap data one envelope to share", () => {
  const cursor = { type: "string", minLength: 1 };
  const event = (tag: string, data: unknown, required = ["event", "data"]) => ({
    type: "object",
    properties: { event: { type: "string", enum: [tag] }, id: cursor, data },
    required,
  });
  const message = (field: string, record: string) => ({
    type: "object",
    properties: {
      [field]: component(record),
      request_id: { type: "string" },
      time: { type: "string", format: "date-time" },
    },
    required: [field],
  });
  const record = { type: "object", properties: { id: { type: "string" } } };
  const source = written({
    Cell: record,
    CellMessage: message("cell", "Cell"),
    CellEvent: event("cell", component("CellMessage")),
    Run: record,
    RunMessage: message("run", "Run"),
    RunEvent: event("run", component("RunMessage")),
    // The cursor is required here, so this event states its own fields.
    ReadyEvent: event("ready", { type: "object" }, ["event", "id", "data"]),
    Event: {
      anyOf: [
        component("CellEvent"),
        component("RunEvent"),
        component("ReadyEvent"),
      ],
    },
  });
  expect(source).toContain(
    [
      "class Envelope(Struct, Generic[_DataT], frozen=True):",
      "    data: _DataT",
      "    id: Annotated[str, Meta(min_length=1)] | UnsetType = UNSET",
    ].join("\n"),
  );
  // An event that carries a record gives it directly, past its message.
  expect(source).toContain(
    [
      'class RunEvent(Envelope[RunMessage], frozen=True, tag_field="event", tag="run"):',
      "    @property",
      "    def record(self) -> Run:",
      "        return self.data.run",
    ].join("\n"),
  );
  expect(source).toContain(
    'class ReadyEvent(Struct, frozen=True, tag_field="event", tag="ready"):\n    data: dict[str, Any]\n    id: Annotated[str, Meta(min_length=1)]',
  );
  // An event evaluates the data it names, so the data comes first.
  expect(source.indexOf("class RunMessage")).toBeLessThan(
    source.indexOf("class RunEvent"),
  );
});

it("gives removals one message, generic in the id each names", () => {
  const document = OpenApi.fromApi(Host.Api, {
    referencePolicy: Host.referencePolicy,
  });
  const source = models(document, options);
  expect(source).toContain(
    [
      "class RemovedMessage(Struct, Generic[_IdT], frozen=True):",
      "    id: _IdT",
      "    request_id: _RequestId | UnsetType = UNSET",
      "    time: _Time | UnsetType = UNSET",
    ].join("\n"),
  );
  expect(source).toContain(
    'class RunRemovedEvent(Envelope[RemovedMessage[RunId]], frozen=True, tag_field="event", tag="run.removed"):',
  );
  // The messages the document names per kind are not written.
  expect(source).not.toContain("class RunRemovedMessage");
  // The id is evaluated where the event is defined, so it comes first.
  expect(source.indexOf('RunId = NewType("RunId"')).toBeLessThan(
    source.indexOf("class RunRemovedEvent"),
  );
});

it("writes adapters from schema references, whatever the schemas are called", () => {
  const document = structuredClone(
    OpenApi.fromApi(Host.Api, { referencePolicy: Host.referencePolicy }),
  ) as unknown as {
    components: { schemas: Record<string, any> };
  };
  const { schemas } = document.components;
  // Rename the project's message and event, and the field that carries it.
  const message = schemas.ProjectMessage;
  delete schemas.ProjectMessage;
  message.properties.workspace = message.properties.project;
  delete message.properties.project;
  message.required = ["workspace"];
  schemas.WorkspaceUpdate = message;
  const event = schemas.ProjectEvent;
  delete schemas.ProjectEvent;
  event.properties.data = component("WorkspaceUpdate");
  schemas.WorkspaceChanged = event;
  for (const union of Object.values(schemas)) {
    if (Array.isArray(union.anyOf)) {
      union.anyOf = union.anyOf.map((member: { $ref?: string }) =>
        member.$ref?.endsWith("/ProjectEvent")
          ? component("WorkspaceChanged")
          : member,
      );
    }
  }

  const source = events(document, options);
  expect(source).toContain(
    "            return protocol.WorkspaceChanged(\n                protocol.WorkspaceUpdate(workspace=value, request_id=request_id, time=time)",
  );
  expect(source).toContain(
    "            protocol.RemovedMessage(\n                id=protocol.ProjectId(object_id), request_id=request_id, time=time",
  );
});

it.each(["ModelUpdate", "Model"])(
  "rejects an occurrence that reuses the %s record in the Python adapter",
  (body) => {
    const { components } = OpenApi.fromApi(ExperimentalHost.Api, {
      referencePolicy: Host.referencePolicy,
    });
    const schemas = {
      ...components.schemas,
      Event: { anyOf: [component(`${body}Event`), component("AliasEvent")] },
      AliasEvent: {
        properties: {
          event: { enum: ["alias"] },
          data: component(`${body}Message`),
        },
      },
    };
    expect(() => events({ components: { schemas } }, options)).toThrow(
      `share the payload class ${body}`,
    );
  },
);

it("gives each operation its call, its result, and a handler in its group", () => {
  const source = calls((visit) => HttpApi.reflect(Host.Api, visit), options);
  expect(source).toContain(
    "MutationProblem: TypeAlias = CommonProblem | protocol.ConflictProblem | protocol.UnsupportedOperationProblem",
  );
  expect(source).toContain(
    [
      "    class Start:",
      '        """Start the notebook\'s runtime, or find the one it has."""',
      "",
      '        ID: Final = "runtime.start"',
      '        METHOD: Final = "PUT"',
      '        PATH: Final = "/notebooks/{notebook_id}/runtime"',
    ].join("\n"),
  );
  expect(source).toContain(
    "async def start(self, call: Notebook.Start.Call, context: _ContextT_contra, /) -> Notebook.Start.Result:",
  );
  // A stream is not a single result, so it has no call.
  expect(source).not.toContain("class Events:");
});

it("has a handler name the status only where it chooses one", () => {
  const source = calls((visit) => HttpApi.reflect(Host.Api, visit), options);
  // Starting a runtime answers 202, or 200 when the notebook already has one.
  expect(source).toContain(
    "Result: TypeAlias = result.Result[tuple[Literal[200, 202], protocol.Runtime], MutationProblem | protocol.DecisionRequiredProblem]",
  );
  expect(source).toContain(
    "case Notebook.Start.Call():\n                return await self._notebook.start(call, context)",
  );
  // Stopping one only ever answers 202, which the dispatcher supplies.
  expect(source).toContain(
    "Result: TypeAlias = result.Result[protocol.Runtime, MutationProblem | protocol.NoRuntimeProblem]",
  );
  expect(source).toContain(
    "case Notebook.Stop.Call():\n                return answered(202, await self._notebook.stop(call, context))",
  );
  // An operation with nothing to answer gives nothing.
  expect(source).toContain(
    "Result: TypeAlias = result.Result[None, MutationProblem]",
  );
});
