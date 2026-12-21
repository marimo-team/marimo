/* Copyright 2026 Marimo. All rights reserved. */
import { Trash2Icon } from "lucide-react";
import type { JSX } from "react";
import type { CellRunStatus } from "@/core/executions";
import {
  getConnectionTooltip,
  isAppInteractionDisabled,
} from "@/core/session/connection-utils";
import type { ConnectionState } from "@/core/session/types";
import { cn } from "@/utils/cn";
import { Events } from "@/utils/events";
import { Button } from "../../ui/button";
import { Tooltip } from "../../ui/tooltip";

export const DeleteButton = (props: {
  status: CellRunStatus;
  connectionState: ConnectionState;
  onClick?: (e: React.MouseEvent<HTMLButtonElement>) => void;
}): JSX.Element => {
  const { status, connectionState, onClick } = props;

  const loading = status === "running" || status === "queued";
  const isDisabled = isAppInteractionDisabled(connectionState);

  let tooltipMsg = null;

  if (isDisabled) {
    tooltipMsg = getConnectionTooltip(connectionState);
  } else if (status === "running") {
    tooltipMsg = "A cell can't be deleted when it's running";
  } else if (status === "queued") {
    tooltipMsg = "A cell can't be deleted when it's queued to run";
  } else {
    tooltipMsg = "Delete";
  }

  return (
    <Tooltip content={tooltipMsg} usePortal={false}>
      <Button
        aria-label="Delete cell"
        variant="ghost"
        size="icon"
        onClick={onClick}
        data-testid="delete-button"
        // Prevent stealing focus
        // This is needed to delete cells when the cell editor
        // is shown temporarily (e.g. when set to `hidden`)
        onMouseDown={Events.preventFocus}
        onKeyDown={(evt) => {
          // Keep native Enter/Space activation from reaching cell navigation.
          if (
            !Events.hasModifier(evt) &&
            (evt.key === "Enter" || evt.key === " ")
          ) {
            evt.stopPropagation();
          }
        }}
        className={cn(
          // shadow-none keeps the focus ring, which an inline boxShadow removes.
          "shadow-none hover:bg-transparent text-destructive/60 hover:text-destructive",
          (isDisabled || loading) && "inactive-button",
        )}
      >
        <Trash2Icon size={14} />
      </Button>
    </Tooltip>
  );
};
