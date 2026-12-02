/* Copyright 2026 Marimo. All rights reserved. */

import { atom, useAtomValue, useSetAtom } from "jotai";
import { useMemo } from "react";
import { cellFocusAtom } from "@/core/cells/focus";
import { outputIsLoading } from "@/core/cells/cell";
import type { CellId } from "@/core/cells/ids";
import type { CellRunStatus } from "@/core/executions";
import { isAppInteractionDisabled } from "@/core/session/connection-utils";
import type { ConnectionState } from "@/core/session/types";
import { useFinePointer } from "@/hooks/useFinePointer";
import { DeleteButton } from "./DeleteButton";
import { useDeleteCellCallback } from "./useDeleteCell";

const hoveredCellIdAtom = atom<CellId | null>(null);

/**
 * Pointer handlers for a cell root. React delegates these events, so cells
 * add no native listeners, and only the hovered cell's shoulder re-renders.
 */
export function useCellHoverProps(cellId: CellId) {
  const setHoveredCellId = useSetAtom(hoveredCellIdAtom);
  return useMemo(
    () => ({
      onPointerEnter: () => setHoveredCellId(cellId),
      onPointerLeave: () =>
        setHoveredCellId((current) => (current === cellId ? null : current)),
    }),
    [cellId, setHoveredCellId],
  );
}

function useIsCellActive(cellId: CellId): boolean {
  const isActiveAtom = useMemo(
    () =>
      atom(
        (get) =>
          get(hoveredCellIdAtom) === cellId ||
          get(cellFocusAtom).focusedCellId === cellId,
      ),
    [cellId],
  );
  return useAtomValue(isActiveAtom);
}

/**
 * The delete control at the bottom corner of a cell.
 *
 * The wrapper always renders, so layout and the hit area stay the same.
 * With a fine pointer, the button mounts only while the cell is hovered or
 * holds focus. Coarse pointers show the button at all times.
 */
export const CellDeleteShoulder = ({
  cellId,
  status,
  connectionState,
  showButton,
}: {
  cellId: CellId;
  status: CellRunStatus;
  connectionState: ConnectionState;
  showButton: boolean;
}) => {
  const deleteCell = useDeleteCellCallback();
  const isFinePointer = useFinePointer();
  const isActive = useIsCellActive(cellId);

  return (
    <div className="shoulder-bottom hover-action">
      {showButton && (isActive || !isFinePointer) && (
        <DeleteButton
          status={status}
          connectionState={connectionState}
          onClick={() => {
            if (
              !outputIsLoading(status) &&
              !isAppInteractionDisabled(connectionState)
            ) {
              deleteCell({ cellId });
            }
          }}
        />
      )}
    </div>
  );
};
