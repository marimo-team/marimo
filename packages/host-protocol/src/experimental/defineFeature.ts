/* Copyright 2026 Marimo. All rights reserved. */

import type { HttpApiEndpoint, HttpApiGroup } from "effect/http-api";
import type { ObjectDefinition } from "../Objects.ts";

export function defineFeature<
  const Object extends ObjectDefinition = never,
  const CatalogRoute extends HttpApiEndpoint.Constraint = never,
  const NotebookRoute extends HttpApiEndpoint.Constraint = never,
  const Group extends HttpApiGroup.Constraint = never,
>({
  objects = [],
  catalog,
  notebook,
  groups = [],
}: {
  objects?: readonly Object[];
  catalog?: { endpoints: readonly CatalogRoute[] };
  notebook?: { endpoints: readonly NotebookRoute[] };
  groups?: readonly Group[];
}) {
  return {
    objects,
    groups,
    catalogEndpoints: catalog?.endpoints ?? [],
    notebookEndpoints: notebook?.endpoints ?? [],
  };
}

export type Feature = ReturnType<typeof defineFeature>;
