/* Copyright 2026 Marimo. All rights reserved. */

import { Schema } from "effect";
import { RuntimeId } from "../model/Ids.ts";
import { defineHostExtension } from "./defineHostExtension.ts";

const strings = Schema.Array(Schema.String);
const EnvironmentVariable = Schema.Struct({
  kind: Schema.Literal("environment-variable"),
  name: Schema.String,
}).annotate({ identifier: "DiscoveryEnvironmentVariable" });
const SafeLiteral = Schema.Struct({
  kind: Schema.Literal("safe-literal"),
  value: Schema.String,
}).annotate({ identifier: "DiscoverySafeLiteral" });
const Configuration = Schema.Struct({
  field: Schema.String,
  value: Schema.Union([EnvironmentVariable, SafeLiteral]),
}).annotate({ identifier: "DiscoveryConfiguration" });
const Origin = Schema.Struct({
  type: Schema.Literals(["environment", "configuration"]),
  label: Schema.String,
}).annotate({ identifier: "DiscoveryOrigin" });
const Dialect = Schema.Struct({
  kind: Schema.Literal("dialect"),
  substrings: strings,
}).annotate({ identifier: "DiscoveryDialect" });
const Storage = Schema.Struct({
  kind: Schema.Literal("storage"),
  protocols: strings,
  backendTypes: strings,
}).annotate({ identifier: "DiscoveryStorage" });

const Source = Schema.Struct({
  id: Schema.String,
  integration: Schema.String,
  category: Schema.Literals(["database", "catalog", "object-storage"]),
  displayName: Schema.String,
  confidence: Schema.Literals(["high", "medium"]),
  origins: Schema.Array(Origin),
  configuration: Schema.Array(Configuration),
  code: Schema.String,
  hidesWhen: Schema.Union([Dialect, Storage]),
}).annotate({ identifier: "DetectedDataSource" });

export default defineHostExtension({
  name: "marimo.data_sources",
  modes: ["edit"],
  record: Schema.Struct({
    runtime_id: RuntimeId,
    sources: Schema.Array(Source),
  }).annotate({
    identifier: "DiscoveredDataSources",
    description:
      "Database and storage connections suggested by the kernel's startup environment, including its configured dotenv files.",
  }),
});
