/* Copyright 2026 Marimo. All rights reserved. */

import {
  CatalogStreamEvent,
  NotebookStreamEvent,
  type ObjectKind,
} from "./protocol.ts";

export const catalogEventNames = CatalogStreamEvent.options.map(
  (schema) => schema.shape.event.options[0],
);
export type CatalogKind = Extract<
  ObjectKind,
  (typeof catalogEventNames)[number]
>;

export const notebookEventNames = NotebookStreamEvent.options.map(
  (schema) => schema.shape.event.options[0],
);
export type NotebookKind = Extract<
  ObjectKind,
  (typeof notebookEventNames)[number]
>;
