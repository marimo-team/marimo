/* Copyright 2026 Marimo. All rights reserved. */

import { SchemaAST } from "effect";
import { makeApi } from "./api/Host.ts";
import * as Notebook from "./api/Notebook.ts";
import { Custom, derive } from "./model/Events.ts";
import { type ObjectDefinition, objects as stableObjects } from "./Objects.ts";
import type { Feature } from "./experimental/defineFeature.ts";

function assertUnique(label: string, names: readonly string[]) {
  const seen = new Set<string>();
  for (const name of names) {
    if (seen.has(name)) {
      throw new Error(`Duplicate ${label}: ${name}`);
    }
    seen.add(name);
  }
}

function validatePayloads(objects: readonly ObjectDefinition[]) {
  // The Python adapter selects the event by payload class.
  const owners = new Map<string | SchemaAST.AST, string>();

  function register(owner: string, ast: SchemaAST.AST) {
    const identifier = SchemaAST.resolveIdentifier(ast);
    const key = identifier ?? ast;
    const previous = owners.get(key);
    if (previous !== undefined) {
      throw new Error(`${previous} and ${owner} share a payload schema`);
    }
    owners.set(key, owner);
    return identifier;
  }

  register("custom", Custom.ast);
  for (const object of objects) {
    const { kind } = object;
    register(kind, object.put.ast);
    if (!object.patch && !object.post) {
      continue;
    }
    for (const operation of ["patch", "post"] as const) {
      const payload = object[operation];
      if (!payload) {
        continue;
      }
      const owner = `${kind}.${operation}`;
      const identifier = register(owner, payload.ast);
      if (!identifier) {
        throw new Error(`${owner} requires a named payload schema`);
      }
      if (payload.fields.id.ast !== object.put.fields.id.ast) {
        throw new Error(`${owner} must use the id schema of ${kind}`);
      }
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
  const events = derive(objects);
  assertUnique(
    "event name",
    events.Event.members.map((member) => member.fields.event.literal),
  );
  validatePayloads(objects);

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
  assertUnique("endpoint group", [
    "Host",
    notebookGroup.identifier,
    ...groups.map((group) => group.identifier),
  ]);
  const Api = makeApi(events, catalogEndpoints, notebookGroup, ...groups);
  return { Api, events, notebookGroup };
}
