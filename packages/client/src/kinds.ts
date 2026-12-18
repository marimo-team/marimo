/* Copyright 2026 Marimo. All rights reserved. */

import {
  CatalogStreamEvent,
  Event,
  type EventOutput,
  NotebookStreamEvent,
  ObjectKind,
} from "./protocol.ts";

// A kind can contain dots. An event suffix is always one segment.
type RelatedEvent<K extends ObjectKind> = Exclude<
  Extract<EventOutput["event"], `${K}.${string}`>,
  ObjectKind | `${K}.${string}.${string}`
>;
export type EventName<K extends string> = K extends ObjectKind
  ? K | RelatedEvent<K>
  : K;

export const eventKinds: ReadonlyMap<string, string> = new Map(
  Event.options.map((schema) => {
    const name = schema.shape.event.options[0];
    const dot = name.lastIndexOf(".");
    const kind =
      dot < 0 || Object.hasOwn(ObjectKind.enum, name)
        ? name
        : name.slice(0, dot);
    return [name, kind];
  }),
);

function objectKinds<Tag extends string>(tags: readonly Tag[]) {
  const names = new Set<string>(tags);
  return ObjectKind.options.filter((kind): kind is Extract<ObjectKind, Tag> =>
    names.has(kind),
  );
}

export const catalogKinds = objectKinds(
  CatalogStreamEvent.options.map((schema) => schema.shape.event.options[0]),
);
export type CatalogKind = (typeof catalogKinds)[number];

export const notebookKinds = objectKinds(
  NotebookStreamEvent.options.map((schema) => schema.shape.event.options[0]),
);
export type NotebookKind = (typeof notebookKinds)[number];
