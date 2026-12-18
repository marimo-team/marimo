/* Copyright 2026 Marimo. All rights reserved. */
import type { EditableCell } from "@/core/notebook/document";

import type { ZodType } from "zod";
import type { RuntimeCell } from "@/core/cells/types";
import type { AppConfig } from "@/core/config/config-schema";
import type { AppMode } from "@/core/mode";

/**
 * The props passed to a cell renderer.
 */
export interface ICellRendererProps<L> {
  /**
   * App Config
   */
  appConfig: AppConfig;

  /**
   * The cells to render.
   */
  cells: RuntimeCell[];

  /**
   * The layout configuration.
   */
  layout: L;

  /**
   * Application mode.
   * As of now, this won't include 'edit' mode.
   */
  mode: AppMode;

  /**
   * Callback to set the layout.
   * @param layout The new layout.
   */
  setLayout: (layout: L) => void;
}

export const LAYOUT_TYPES = ["vertical", "grid", "slides"] as const;
export type LayoutType = (typeof LAYOUT_TYPES)[number];
export function isLayoutType(value: string): value is LayoutType {
  return (LAYOUT_TYPES as readonly string[]).includes(value);
}
/**
 * Overridable layout types.
 * These types can override the current layout via a URL parameter.
 */
export const OVERRIDABLE_LAYOUT_TYPES: LayoutType[] = ["slides"];

/**
 * A cell renderer plugin.
 * @template S The layout as stored at rest, in its serialized form.
 * @template L The layout as used by the renderer.
 *
 * We have 2 different forms since cells don't have IDs at rest.
 * The mapping allows us to map between indexed-based cells and ID-based cells.
 */
export interface ICellRendererPlugin<S, L> {
  type: LayoutType;

  name: string;

  /**
   * Validate the layout data. Use [zod](https://zod.dev/) to validate the data.
   */
  validator: ZodType<S>;

  // Take a serialized layout and a list of cells, and return a layout object.
  deserializeLayout: (layout: S, cells: EditableCell[]) => L;
  // Take the in-memory layout object and a list of cells, and return a serialized layout.
  serializeLayout: (layout: L, cells: EditableCell[]) => S;

  Component: React.FC<ICellRendererProps<L>>;

  getInitialLayout: (cells: EditableCell[]) => L;
}
