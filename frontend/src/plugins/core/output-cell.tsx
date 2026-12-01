/* Copyright 2026 Marimo. All rights reserved. */
import { createContext, type ReactNode, useContext } from "react";
import type { CellId } from "@/core/cells/ids";

/**
 * The cell whose output is rendering, so a trust check can ask about that
 * output rather than the whole page. Null when it is unknown.
 */
export const OutputCellContext = createContext<CellId | null>(null);

export function useOutputCell(): CellId | null {
  return useContext(OutputCellContext);
}

// A marimo element renders into its own React root, which does not inherit
// context. RenderHTML records the cell of each marimo element it creates, so
// that root can provide it. The record is kept out of the DOM, so output
// HTML cannot claim another cell.
const elementCells = new WeakMap<Element, CellId>();
const refs = new Map<CellId, (element: HTMLElement | null) => void>();

/** A ref that records `cellId` as the cell of the element it is attached to. */
export function outputCellRef(cellId: CellId) {
  let ref = refs.get(cellId);
  if (!ref) {
    ref = (element) => {
      if (element) {
        elementCells.set(element, cellId);
      }
    };
    refs.set(cellId, ref);
  }
  return ref;
}

/**
 * Provides the cell RenderHTML recorded for `host`.
 *
 * Read when the host's root renders, which is after the commit that attached
 * the ref.
 */
export const HostOutputCell = ({
  host,
  children,
}: {
  host: Element;
  children: ReactNode;
}) => {
  const cellId = elementCells.get(host) ?? null;
  return <OutputCellContext value={cellId}>{children}</OutputCellContext>;
};
