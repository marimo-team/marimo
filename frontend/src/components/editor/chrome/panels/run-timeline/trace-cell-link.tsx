/* Copyright 2026 Marimo. All rights reserved. */

import { CellLinkAnchor } from "@/components/editor/links/cell-link";
import { useCellIds, useCellNames } from "@/core/cells/cells";
import type { CellId } from "@/core/cells/ids";
import { isInternalCellName } from "@/core/cells/names";

/** Label a cell by its current position and name, or by ID if it has left the notebook. */
export function TraceCellLink({
  cellId,
  className,
}: {
  cellId: CellId;
  className?: string;
}) {
  const index = useCellIds().indexOf(cellId);
  const name = useCellNames()[cellId];
  const cellLabel = index < 0 ? `Cell ${cellId}` : `cell-${index}`;
  const displayName = isInternalCellName(name) ? undefined : name;
  return (
    <CellLinkAnchor
      cellId={cellId}
      className={className}
      label={displayName ? `${cellLabel} ${displayName}` : cellLabel}
    >
      <span className="cell-link-number">{cellLabel}</span>
      {displayName && <span className="cell-link-name"> {displayName}</span>}
    </CellLinkAnchor>
  );
}
