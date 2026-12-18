/* Copyright 2026 Marimo. All rights reserved. */

/** The events each stream carries, derived from the object table. */

import { Schema } from "effect";
import { Cursor, event, message } from "../internal/events.ts";
import { Timestamp } from "./Ids.ts";
import type {
  ObjectDefinition,
  RemovableObjectDefinition,
  StreamName,
} from "../Objects.ts";

const list = new Intl.ListFormat("en", { type: "conjunction" });
const title = (kind: string) =>
  kind
    .split(".")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join("");
const carriers = (streams: ReadonlyArray<StreamName>) =>
  `carried by the ${list.format(streams)} ${streams.length > 1 ? "streams" : "stream"}`;

function changed<
  const Kind extends string,
  S extends Schema.Constraint,
>(object: {
  readonly kind: Kind;
  readonly schema: S;
  readonly streams: ReadonlyArray<StreamName>;
}) {
  const { kind } = object;
  const data = message({ [kind]: object.schema } as {
    readonly [K in Kind]: S;
  }).annotate({
    description: `The data of the \`${kind}\` event. The ${kind} as it now is.`,
    identifier: `${title(kind)}Message`,
  });
  return event(kind, data, { id: Schema.optionalKey(Cursor) }).annotate({
    description: `The \`${kind}\` event, ${carriers(object.streams)}.`,
    identifier: `${title(kind)}Event`,
  });
}

function removed<
  const Kind extends string,
  Id extends Schema.Constraint,
>(object: {
  readonly kind: Kind;
  readonly schema: { readonly fields: { readonly id: Id } };
  readonly streams: ReadonlyArray<StreamName>;
}) {
  const name = `${object.kind}.removed` as const;
  let description = `The data of the \`${name}\` event. The id of the ${object.kind} to delete from the client's view.`;
  if (object.kind === "notebook") {
    description += " Clients also discard the notebook's document and cells.";
  } else if (object.kind === "execution") {
    description += " Clients also discard every item with that `execution_id`.";
  }
  const data = message({
    id: object.schema.fields.id,
  }).annotate({
    description,
    identifier: `${title(object.kind)}RemovedMessage`,
  });
  return event(name, data, {
    id: Schema.optionalKey(Cursor),
  }).annotate({
    description: `The \`${name}\` event, ${carriers(object.streams)}.`,
    identifier: `${title(object.kind)}RemovedEvent`,
  });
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

const CustomMessage = Schema.Struct({
  custom: Custom,
  request_id: Schema.optionalKey(
    Schema.String.annotateKey({
      description:
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
    }),
  ),
  time: Timestamp.annotateKey({
    description: "When the host published this event. Preserved on replay.",
  }),
}).annotate({
  description:
    "The data of a `custom` event. This envelope is standardized; the custom type and payload are defined by their producer.",
  identifier: "CustomMessage",
});

const CustomEvent = event("custom", CustomMessage, {
  id: Schema.optionalKey(Cursor),
}).annotate({
  description: "The `custom` event, carried by the notebook stream.",
  identifier: "CustomEvent",
});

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
  ? ReturnType<typeof changed<O["kind"], O["schema"]>>
  : never;
type Removed<O> = O extends RemovableObjectDefinition
  ? ReturnType<typeof removed<O["kind"], O["schema"]["fields"]["id"]>>
  : never;
type CarriedBy<O, Stream extends StreamName> = O extends ObjectDefinition
  ? Stream extends O["streams"][number]
    ? O
    : never
  : never;

// One schema per object, so every union that carries it shares a definition.
const built = new WeakMap<
  ObjectDefinition,
  ReadonlyArray<Schema.Constraint | undefined>
>();
function build(object: ObjectDefinition) {
  let schemas = built.get(object);
  if (!schemas) {
    schemas = [changed(object), object.removable ? removed(object) : undefined];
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

// Each object contributes its event and its `.removed` event when it has one.
function events<
  const Objects extends ReadonlyArray<ObjectDefinition>,
  const Others extends ReadonlyArray<Schema.Constraint> = readonly [],
>(objects: Objects, others?: Others) {
  const members = [
    ...objects.map((object) => build(object)[0]),
    ...(others ?? []),
    ...objects.flatMap((object) => build(object)[1] ?? []),
    ResetEvent,
    ReadyEvent,
  ] as unknown as ReadonlyArray<
    | Changed<Objects[number]>
    | Removed<Objects[number]>
    | Others[number]
    | typeof ResetEvent
    | typeof ReadyEvent
  >;
  return Schema.Union(members);
}

/**
 * Derive the stream schemas from the published objects.
 *
 * `notebookEvents` are events on the notebook stream that are not the state
 * of an object, so no object derives them and no snapshot carries them.
 */
export function derive<
  const Objects extends ReadonlyArray<ObjectDefinition>,
  const NotebookEvents extends ReadonlyArray<Schema.Constraint> = readonly [],
>(objects: Objects, notebookEvents?: NotebookEvents) {
  const kinds = (stream: StreamName) =>
    carriedBy(objects, stream).map((object) => object.kind);
  const others = [
    CustomEvent,
    ...(notebookEvents ?? []),
  ] as unknown as readonly [typeof CustomEvent, ...NotebookEvents];
  return {
    CatalogStreamEvent: events(carriedBy(objects, "catalog")).annotate({
      description: "Any event the catalog stream carries.",
      identifier: "CatalogStreamEvent",
    }),
    NotebookStreamEvent: events(
      carriedBy(objects, "notebook"),
      others,
    ).annotate({
      description: "Any event a notebook stream carries.",
      identifier: "NotebookStreamEvent",
    }),
    Event: events(objects, others).annotate({
      description:
        "A record, removal, or control message from a host stream. The data is decoded JSON. Snapshot records and reset events omit the cursor, and ready and live events carry it. Unknown event names belong to later versions or host extensions.",
      identifier: "Event",
    }),
    ObjectKind: Schema.Literals([
      ...objects.map((object) => object.kind),
      "custom",
    ]).annotate({
      description: `The kinds a stream carries, and the values \`kinds\` accepts. The catalog stream carries ${list.format(kinds("catalog"))}. A notebook's stream carries ${list.format([...kinds("notebook"), "custom"])}. Custom events describe occurrences rather than object state.`,
      identifier: "ObjectKind",
    }),
  };
}
