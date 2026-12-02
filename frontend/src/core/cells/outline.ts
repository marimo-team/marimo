/* Copyright 2026 Marimo. All rights reserved. */

import type { CellId } from "./ids";

/**
 * Table of contents outline.
 */
export interface OutlineItem {
  /**
   * The human-readable heading name (plain text).
   */
  name: string;
  /**
   * The heading's inner HTML, preserving rich content like LaTeX.
   * When present and different from `name`, the outline should
   * render this instead of the plain-text `name`.
   */
  html?: string;
  /** The heading's ID, if present. Otherwise, match by name and level. */
  id?: string;
  /**
   * The level of the item.
   * h1 -> 1
   * h2 -> 2
   * etc.
   */
  level: number;
}

export interface Outline {
  items: OutlineItem[];
}

export interface NotebookOutlineItem extends OutlineItem {
  cellId: CellId;
}
