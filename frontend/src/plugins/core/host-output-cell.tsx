/* Copyright 2026 Marimo. All rights reserved. */
import type { ReactNode } from "react";
import { OutputCellContext, recordedOutputCell } from "./output-cell";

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
  return (
    <OutputCellContext value={recordedOutputCell(host)}>
      {children}
    </OutputCellContext>
  );
};
