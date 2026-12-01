/* Copyright 2026 Marimo. All rights reserved. */

import { CellLinkAnchor } from "@/components/editor/links/cell-link";
import { useCellIds, useCellNames } from "@/core/cells/cells";
import type { CellId } from "@/core/cells/ids";
import { isInternalCellName } from "@/core/cells/names";

export function TraceCellLink({
  cellId,
  className,
}: {
  cellId: CellId;
  className?: string;
}) {
  const index = useCellIds().indexOf(cellId);
  const name = useCellNames()[cellId];
  const number = index < 0 ? `Cell ${cellId}` : `cell-${index}`;
  const displayName = isInternalCellName(name) ? undefined : name;
  return (
    <CellLinkAnchor
      cellId={cellId}
      className={className}
      label={displayName ? `${number} ${displayName}` : number}
    >
      <span className="cell-link-number">{number}</span>
      {displayName && (
        <>
          {" "}
          <span className="cell-link-name">{displayName}</span>
        </>
      )}
    </CellLinkAnchor>
  );
}
