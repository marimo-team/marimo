/* Copyright 2026 Marimo. All rights reserved. */

import type { Schema } from "effect";
import type { HttpApiEndpoint } from "effect/http-api";
import { defineFeature } from "../experimental/defineFeature.ts";
import { makeGroup } from "../internal/http.ts";

type SessionMode = "edit" | "run";
export type ExtensionModes = readonly [SessionMode, ...SessionMode[]];

/** Define a marimo host extension scoped to one notebook. */
export function defineHostExtension<
  const Name extends `marimo.${string}`,
  S extends Schema.Constraint,
  const Endpoints extends readonly [
    HttpApiEndpoint.Constraint,
    ...HttpApiEndpoint.Constraint[],
  ] = never,
>(extension: {
  name: Name;
  /** Marimo opens the extension once per loaded notebook in these session modes. */
  modes: ExtensionModes;
  record: S;
  endpoints?: Endpoints;
}) {
  const { name, record, endpoints } = extension;
  const prefix = `/extensions/${name}/notebooks/:notebook_id` as const;
  const groups = endpoints
    ? [makeGroup(name, ...endpoints).prefix(prefix)]
    : [];
  return {
    name,
    modes: extension.modes,
    ...defineFeature({
      groups,
      objects: [
        { kind: name, schema: record, streams: ["notebook"], removable: false },
      ],
    }),
  };
}
