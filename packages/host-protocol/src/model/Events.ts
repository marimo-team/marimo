/* Copyright 2026 Marimo. All rights reserved. */

/** The events each stream carries, derived from the object table. */

import { Schema } from "effect";
import { Cursor, event, message, timedMessage } from "../internal/events.ts";
import type {
  ObjectDefinition,
  RemovableObjectDefinition,
  StreamName,
} from "../Objects.ts";

const list = new Intl.ListFormat("en", { type: "conjunction" });
const title = (name: string) =>
  name
    .split(".")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join("");

function streamEvent<const Name extends string, Data extends Schema.Constraint>(
  name: Name,
  data: Data,
  streams: ReadonlyArray<StreamName>,
) {
  const label = streams.length > 1 ? "streams" : "stream";
  return event(name, data, { id: Schema.optionalKey(Cursor) }).annotate({
    description: `The \`${name}\` event, carried by the ${list.format(streams)} ${label}.`,
    identifier: `${title(name)}Event`,
  });
}

function changed<const Kind extends string, S extends Schema.Constraint>(
  kind: Kind,
  record: S,
  streams: ReadonlyArray<StreamName>,
) {
  const data = message({ [kind]: record } as {
    readonly [K in Kind]: S;
  }).annotate({
    description: `The data of the \`${kind}\` event. The ${kind} as it now is.`,
    identifier: `${title(kind)}Message`,
  });
  return streamEvent(kind, data, streams);
}

function removed<const Kind extends string, Id extends Schema.Constraint>(
  kind: Kind,
  id: Id,
  streams: ReadonlyArray<StreamName>,
) {
  const name = `${kind}.removed` as const;
  let description = `The data of the \`${name}\` event. The id of the ${kind} to delete from the client's view.`;
  if (kind === "notebook") {
    description += " Clients also discard the notebook's document and cells.";
  } else if (kind === "execution") {
    description += " Clients also discard every item with that `execution_id`.";
  }
  const data = message({ id }).annotate({
    description,
    identifier: `${title(name)}Message`,
  });
  return streamEvent(name, data, streams);
}

function timedEvent<
  const Name extends string,
  const Fields extends Schema.Struct.Fields,
>(name: Name, fields: Fields, streams: ReadonlyArray<StreamName>) {
  const data = timedMessage(fields).annotate({
    identifier: `${title(name)}Message`,
  });
  return streamEvent(name, data, streams);
}

function patched<const Kind extends string, S extends Schema.Constraint>(
  kind: Kind,
  patch: S,
  streams: ReadonlyArray<StreamName>,
) {
  return timedEvent(`${kind}.patched`, { patch }, streams);
}

function posted<const Kind extends string, S extends Schema.Constraint>(
  kind: Kind,
  message: S,
  streams: ReadonlyArray<StreamName>,
) {
  return timedEvent(`${kind}.posted`, { message }, streams);
}

export const JsonValue = Schema.Json.annotate({ identifier: "JsonValue" });

export const Custom = Schema.Struct({
  type: Schema.String.check(Schema.isMinCodePoints(1)).annotateKey({
    description:
      "A namespaced event type under a namespace the producer controls, such as `marimo.pair.agent-message`. Clients ignore types they do not recognize while retaining the stream cursor.",
  }),
  data: JsonValue.annotateKey({
    description:
      "Any JSON value, including null. The producer defines its schema and consumers of the type validate it.",
  }),
}).annotate({
  description:
    "A notebook occurrence with a producer-defined payload. It is replayed\nwhile event history is retained. Delivery is limited to live events\nand replay on the notebook stream, with `run_id` omitted from the\nstream's filters. The notebook is identified by the stream.\n",
  identifier: "Custom",
});

const CustomMessage = timedMessage({ custom: Custom }).annotate({
  description:
    "The data of a `custom` event. This envelope is standardized; the custom type and payload are defined by their producer.",
  identifier: "CustomMessage",
});

const CustomEvent = streamEvent("custom", CustomMessage, ["notebook"]);

const ResetEvent = event("reset", Schema.Record(Schema.String, Schema.Never), {
  id: Schema.optionalKey(Cursor),
}).annotate({
  description: "The `reset` event, carried by every stream.",
  identifier: "ResetEvent",
});

const ReadyEvent = event("ready", Schema.Record(Schema.String, Schema.Never), {
  id: Cursor,
}).annotate({
  description: "The `ready` event, carried by every stream.",
  identifier: "ReadyEvent",
});

type Changed<O> = O extends ObjectDefinition
  ? ReturnType<typeof changed<O["kind"], O["put"]>>
  : never;
// A runtime boolean can enable removals. An omitted flag indexes to never.
type Removed<O> = O extends ObjectDefinition & {
  readonly put: RemovableObjectDefinition["put"];
}
  ? true extends O["delete" & keyof O]
    ? ReturnType<typeof removed<O["kind"], O["put"]["fields"]["id"]>>
    : never
  : never;
type Patched<O> = O extends ObjectDefinition & {
  readonly patch?: infer S;
}
  ? S extends Schema.Constraint
    ? ReturnType<typeof patched<O["kind"], S>>
    : never
  : never;
type Posted<O> = O extends ObjectDefinition & {
  readonly post?: infer S;
}
  ? S extends Schema.Constraint
    ? ReturnType<typeof posted<O["kind"], S>>
    : never
  : never;
type CarriedBy<O, Stream extends StreamName> = O extends ObjectDefinition
  ? Stream extends O["streams"][number]
    ? O
    : never
  : never;

function objectEvents(object: ObjectDefinition) {
  const { kind, streams, patch, post } = object;
  return {
    record: changed(kind, object.put, streams),
    patch: patch && patched(kind, patch, streams),
    post: post && posted(kind, post, streams),
    removal: object.delete
      ? removed(kind, object.put.fields.id, streams)
      : undefined,
  };
}

// Share the same schemas across all unions that carry this object.
const built = new WeakMap<ObjectDefinition, ReturnType<typeof objectEvents>>();
function build(object: ObjectDefinition) {
  let schemas = built.get(object);
  if (!schemas) {
    schemas = objectEvents(object);
    built.set(object, schemas);
  }
  return schemas;
}

function carriedBy<
  const Objects extends ReadonlyArray<ObjectDefinition>,
  const Stream extends StreamName,
>(objects: Objects, stream: Stream) {
  return objects.filter(
    (object): object is CarriedBy<Objects[number], Stream> =>
      object.streams.includes(stream),
  );
}

function events<
  const Objects extends ReadonlyArray<ObjectDefinition>,
  const Others extends ReadonlyArray<Schema.Constraint> = readonly [],
>(objects: Objects, others?: Others) {
  const schemas = objects.map(build);
  const members = [
    ...schemas.map((schema) => schema.record),
    ...(others ?? []),
    ...schemas.flatMap((schema) => schema.patch ?? []),
    ...schemas.flatMap((schema) => schema.post ?? []),
    ...schemas.flatMap((schema) => schema.removal ?? []),
    ResetEvent,
    ReadyEvent,
  ] as unknown as ReadonlyArray<
    | Changed<Objects[number]>
    | Patched<Objects[number]>
    | Posted<Objects[number]>
    | Removed<Objects[number]>
    | Others[number]
    | typeof ResetEvent
    | typeof ReadyEvent
  >;
  return Schema.Union(members);
}

/** Derive the stream schemas from the published objects. */
export function derive<const Objects extends ReadonlyArray<ObjectDefinition>>(
  objects: Objects,
) {
  const catalog = carriedBy(objects, "catalog");
  const notebook = carriedBy(objects, "notebook");
  const kinds = (entries: readonly ObjectDefinition[]) =>
    entries.map(({ kind }) => kind);
  return {
    CatalogStreamEvent: events(catalog).annotate({
      description: "Any event the catalog stream carries.",
      identifier: "CatalogStreamEvent",
    }),
    NotebookStreamEvent: events(notebook, [CustomEvent]).annotate({
      description: "Any event a notebook stream carries.",
      identifier: "NotebookStreamEvent",
    }),
    Event: events(objects, [CustomEvent]).annotate({
      description:
        "A record, removal, or control message from a host stream. The data is decoded JSON. Snapshot records and reset events omit the cursor, and ready and live events carry it. Unknown event names belong to later versions or host extensions.",
      identifier: "Event",
    }),
    ObjectKind: Schema.Literals([...kinds(objects), "custom"]).annotate({
      description: `The kinds a stream carries, and the values \`kinds\` accepts. The catalog stream carries ${list.format(kinds(catalog))}. A notebook's stream carries ${list.format([...kinds(notebook), "custom"])}. Custom events describe occurrences rather than object state.`,
      identifier: "ObjectKind",
    }),
  };
}
