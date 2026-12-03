/* Copyright 2026 Marimo. All rights reserved. */

import { renderMinimalShortcut } from "@/components/shortcuts/renderShortcut";
import { Tooltip } from "@/components/ui/tooltip";
import type { ActionButton } from "../actions/types";

export function CellActionBody({ action }: { action: ActionButton }) {
  const body = (
    <div className="flex items-center flex-1">
      {action.icon && (
        <div className="mr-2 w-5 text-muted-foreground">{action.icon}</div>
      )}
      <div className="flex-1">{action.label}</div>
      <div className="shrink-0 text-sm">
        {action.hotkey && renderMinimalShortcut(action.hotkey)}
        {action.rightElement}
      </div>
    </div>
  );

  return action.tooltip ? (
    <Tooltip content={action.tooltip} delayDuration={100}>
      {body}
    </Tooltip>
  ) : (
    body
  );
}
