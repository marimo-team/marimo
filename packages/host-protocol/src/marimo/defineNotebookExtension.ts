/* Copyright 2026 Marimo. All rights reserved. */

import type { Schema } from "effect";
import type { HttpApiEndpoint } from "effect/http-api";
import { defineFeature } from "../experimental/defineFeature.ts";
import { makeGroup } from "../internal/http.ts";

/** Define a notebook singleton and mount its relative routes under its name. */
export function defineNotebookExtension<
  const Name extends `marimo.${string}`,
  S extends Schema.Constraint,
  const Endpoints extends readonly [
    HttpApiEndpoint.Constraint,
    ...HttpApiEndpoint.Constraint[],
  ],
>(extension: { name: Name; record: S; endpoints: Endpoints }) {
  const { name, record, endpoints } = extension;
  const prefix = `/extensions/${name}/notebooks/:notebook_id` as const;
  const group = makeGroup(name, ...endpoints).prefix(prefix);
  return {
    name,
    ...defineFeature({
      groups: [group],
      objects: [
        { kind: name, schema: record, streams: ["notebook"], removable: false },
      ],
    }),
  };
}
