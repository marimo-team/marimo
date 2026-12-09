/* Copyright 2026 Marimo. All rights reserved. */

import type { Schema } from "effect";
import type { HttpApiEndpoint, HttpApiGroup } from "effect/http-api";
import type { ObjectDefinition } from "../Objects.ts";

/** A notebook stream event that reports an occurrence, not an object's state. */
export interface NotebookEventDefinition {
  /** The event's wire name, such as `model.update`. */
  readonly name: string;
  readonly schema: Schema.Constraint & {
    readonly fields: { readonly event: Schema.Literal<string> };
  };
}

export function defineFeature<
  const Object extends ObjectDefinition = never,
  const CatalogRoute extends HttpApiEndpoint.Constraint = never,
  const NotebookRoute extends HttpApiEndpoint.Constraint = never,
  const Group extends HttpApiGroup.Constraint = never,
  const NotebookEvent extends NotebookEventDefinition = never,
>({
  objects = [],
  catalog,
  notebook,
  groups = [],
}: {
  objects?: readonly Object[];
  catalog?: { endpoints: readonly CatalogRoute[] };
  notebook?: {
    endpoints?: readonly NotebookRoute[];
    events?: readonly NotebookEvent[];
  };
  groups?: readonly Group[];
}) {
  return {
    objects,
    groups,
    catalogEndpoints: catalog?.endpoints ?? [],
    notebookEndpoints: notebook?.endpoints ?? [],
    notebookEvents: notebook?.events ?? [],
  };
}

export type Feature = ReturnType<typeof defineFeature>;
