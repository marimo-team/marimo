/* Copyright 2026 Marimo. All rights reserved. */

/** The objects a host publishes and the event streams that carry each. */

import type { Schema } from "effect";
import { Host, Notebook, Project } from "./model/Catalog.ts";
import { Cell, Document } from "./model/Document.ts";
import { Execution, Run } from "./model/Execution.ts";
import { Console, Input, Output, Variable } from "./model/Items.ts";
import { Attachment, Runtime } from "./model/Runtime.ts";

/** The catalog stream is `/events`. A notebook stream is `/notebooks/{notebook_id}/events`. */
export type StreamName = "catalog" | "notebook";

// Removals reuse `fields.id`. Checking `Type.id` rules out optional IDs.
type Identified = Schema.Constraint & {
  readonly fields: { readonly id: Schema.Constraint };
  readonly Type: { readonly id: unknown };
};

export type ObjectDefinition = {
  /** The full record uses this name for both the event and the field in `data`. */
  readonly kind: string;
  readonly streams: ReadonlyArray<StreamName>;
  // A leftover `removable: true` would silently disable removals.
  readonly removable?: never;
} & (
  | {
      readonly put: Schema.Constraint;
      readonly patch?: never;
      readonly post?: never;
      readonly delete?: false;
    }
  | {
      readonly put: Identified;
      readonly patch?: Identified;
      readonly post?: Identified;
      readonly delete?: boolean;
    }
);

export type RemovableObjectDefinition = ObjectDefinition & {
  readonly delete: true;
};

const catalog = ["catalog"] as const;
const notebook = ["notebook"] as const;
const both = ["catalog", "notebook"] as const;

export const objects = [
  { kind: "host", put: Host, streams: catalog },
  { kind: "project", put: Project, streams: catalog, delete: true },
  { kind: "notebook", put: Notebook, streams: both, delete: true },
  { kind: "document", put: Document, streams: notebook },
  { kind: "cell", put: Cell, streams: notebook, delete: true },
  { kind: "runtime", put: Runtime, streams: both, delete: true },
  { kind: "attachment", put: Attachment, streams: both, delete: true },
  { kind: "run", put: Run, streams: notebook, delete: true },
  { kind: "execution", put: Execution, streams: notebook, delete: true },
  { kind: "output", put: Output, streams: notebook },
  { kind: "console", put: Console, streams: notebook, delete: true },
  { kind: "input", put: Input, streams: notebook },
  { kind: "variable", put: Variable, streams: notebook, delete: true },
] as const satisfies ReadonlyArray<ObjectDefinition>;
