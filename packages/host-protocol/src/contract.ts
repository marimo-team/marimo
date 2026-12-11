/* Copyright 2026 Marimo. All rights reserved. */

import { Schema } from "effect";
import { makeApi } from "./api/Host.ts";
import * as Notebook from "./api/Notebook.ts";
import { Custom, derive } from "./model/Events.ts";
import { type ObjectDefinition, objects as stableObjects } from "./Objects.ts";
import type { Feature, NotebookEvent } from "./experimental/defineFeature.ts";

function validateEvents(
  objects: readonly ObjectDefinition[],
  notebookEvents: readonly NotebookEvent[],
) {
  const eventNames = new Set(["custom", "ready", "reset"]);
  const claim = (name: string) => {
    if (eventNames.has(name)) {
      throw new Error(`Duplicate event name: ${name}`);
    }
    eventNames.add(name);
  };
  // The Python record adapter dispatches on the payload class alone.
  const payloads = new Map<ObjectDefinition["schema"]["ast"], string>([
    [Custom.ast, "custom"],
  ]);
  for (const { kind, schema, removable } of objects) {
    for (const name of removable ? [kind, `${kind}.removed`] : [kind]) {
      claim(name);
    }
    const owner = payloads.get(schema.ast);
    if (owner !== undefined) {
      throw new Error(
        `Object kinds ${owner} and ${kind} share a payload schema`,
      );
    }
    payloads.set(schema.ast, kind);
  }
  for (const schema of notebookEvents) {
    claim(schema.fields.event.literal);
    const kind = Schema.resolveAnnotations(schema)?.["x-marimo-event-kind"];
    if (
      kind !== undefined &&
      !objects.some(
        (object) => object.kind === kind && object.streams.includes("notebook"),
      )
    ) {
      throw new Error(`Unknown notebook event kind: ${kind}`);
    }
  }
}

export function makeHostContract<const F extends Feature>(
  features: readonly F[],
) {
  const objects = [
    ...stableObjects,
    ...features.flatMap<F["objects"][number]>((feature) => feature.objects),
  ];
  const notebookEvents = features.flatMap<F["notebookEvents"][number]>(
    (feature) => feature.notebookEvents,
  );
  validateEvents(objects, notebookEvents);
  const events = derive(objects, notebookEvents);
  const notebookGroup = Notebook.group(
    events.NotebookStreamEvent,
    ...features.flatMap<F["notebookEndpoints"][number]>(
      (feature) => feature.notebookEndpoints,
    ),
  );
  const catalogEndpoints = features.flatMap<F["catalogEndpoints"][number]>(
    (feature) => feature.catalogEndpoints,
  );
  const groups = features.flatMap<F["groups"][number]>(
    (feature) => feature.groups,
  );
  const names = new Set(["Host", notebookGroup.identifier]);
  for (const { identifier } of groups) {
    if (names.has(identifier)) {
      throw new Error(`Duplicate endpoint group: ${identifier}`);
    }
    names.add(identifier);
  }
  const Api = makeApi(events, catalogEndpoints, notebookGroup, ...groups);
  return { Api, events, notebookGroup };
}
