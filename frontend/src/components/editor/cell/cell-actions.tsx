/* Copyright 2026 Marimo. All rights reserved. */

import { CommandList } from "cmdk";
import { useAtomValue } from "jotai";
/* Copyright 2026 Marimo. All rights reserved. */
import React, {
  Fragment,
  type PropsWithChildren,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
} from "react";
import useEvent from "react-use-event-hook";
import { getCellForDomProps } from "@/components/data-table/cell-utils";
import {
  renderMinimalShortcut,
  renderShortcut,
} from "@/components/shortcuts/renderShortcut";
import {
  Command,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandSeparator,
} from "@/components/ui/command";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import {
  Tooltip,
  TooltipContent,
  TooltipRoot,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { useRestoreFocus } from "@/components/ui/use-restore-focus";
import { cellFocusDetailsAtom } from "@/core/cells/focus";
import type { CellId } from "@/core/cells/ids";
import { cn } from "@/utils/cn";
import {
  type CellActionButtonProps,
  useCellActionButtons,
} from "../actions/useCellActionButton";
import { raf2 } from "../navigation/focus-utils";

interface Props extends CellActionButtonProps {
  children: React.ReactNode;
  showTooltip?: boolean;
}

export interface CellActionsDropdownHandle {
  toggle: () => void;
}

const CellActionsDropdownInternal = (
  { children, showTooltip = true, ...props }: Props,
  ref: React.Ref<CellActionsDropdownHandle>,
) => {
  const [open, setOpen] = useState(false);
  const pendingAction = useRef<(() => void) | null>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  // store the last focused element so we can restore it when the popover closes
  const restoreFocus = useRestoreFocus();

  const handleScrollIntoView = useEvent(() => {
    raf2(() => {
      if (buttonRef.current) {
        buttonRef.current.scrollIntoView({
          behavior: "auto",
          block: "nearest",
        });
      }
    });
  });

  const handleOpenChange: typeof setOpen = useEvent((nextOpenOrCallback) => {
    // Scroll the button into view when opening the popover
    // This can be out of view if the popover and a cell's code is
    // hidden at the same time.
    setOpen((prevOpen) => {
      const nextOpen =
        typeof nextOpenOrCallback === "function"
          ? nextOpenOrCallback(prevOpen)
          : nextOpenOrCallback;
      if (nextOpen) {
        handleScrollIntoView();
      }
      return nextOpen;
    });
  });

  useImperativeHandle(ref, () => ({
    toggle: () => handleOpenChange((prev) => !prev),
  }));

  const content = (
    <PopoverContent
      className="w-[300px] p-0 pt-1 overflow-auto"
      scrollable={true}
      {...restoreFocus}
      onCloseAutoFocus={(event) => {
        restoreFocus.onCloseAutoFocus(event);
        const action = pendingAction.current;
        pendingAction.current = null;
        if (action) {
          // Restore focus before the action moves it or hides the editor.
          event.preventDefault();
          action();
        }
      }}
    >
      <CellActionsCommand
        cell={props}
        closePopover={(action) => {
          pendingAction.current = action ?? null;
          setOpen(false);
        }}
      />
    </PopoverContent>
  );

  if (!showTooltip) {
    return (
      <Popover open={open} onOpenChange={handleOpenChange}>
        <PopoverTrigger asChild={true}>{children}</PopoverTrigger>
        {content}
      </Popover>
    );
  }

  const tooltipContent = (
    <TooltipContent tabIndex={-1}>
      {renderShortcut("cell.cellActions")}
    </TooltipContent>
  );

  return (
    <Popover open={open} onOpenChange={handleOpenChange}>
      <TooltipRoot delayDuration={200} disableHoverableContent={true}>
        {!open && tooltipContent}
        {/* This creates a warning in React due to nested <button> elements.
        Adding asChild could fix this, but it also changes the styling (is hidden) of the button when
        the Popover is open. */}
        <TooltipTrigger ref={buttonRef}>
          <PopoverTrigger className="flex">{children}</PopoverTrigger>
        </TooltipTrigger>
      </TooltipRoot>
      {content}
    </Popover>
  );
};

function CellActionsCommand({
  cell,
  closePopover,
}: {
  cell: CellActionButtonProps;
  closePopover: (action?: () => void) => void;
}) {
  const actions = useCellActionButtons({ cell, closePopover });

  const visibleActions = actions
    .map((group) => group.filter((action) => !action.redundant))
    .filter((group) => group.length > 0);

  return (
    <Command>
      <CommandInput
        placeholder="Search actions..."
        className="h-6 m-1"
        {...getCellForDomProps(cell.cellId)}
      />
      <CommandList>
        <CommandEmpty>No results</CommandEmpty>
        {visibleActions.map((group, i) => (
          <Fragment key={i}>
            <CommandGroup key={i}>
              {group.map((action) => {
                let body = (
                  <div className="flex items-center flex-1">
                    {action.icon && (
                      <div className="mr-2 w-5 text-muted-foreground">
                        {action.icon}
                      </div>
                    )}
                    <div className="flex-1">{action.label}</div>
                    <div className="shrink-0 text-sm">
                      {action.hotkey && renderMinimalShortcut(action.hotkey)}
                      {action.rightElement}
                    </div>
                  </div>
                );

                if (action.tooltip) {
                  body = (
                    <Tooltip content={action.tooltip} delayDuration={100}>
                      {body}
                    </Tooltip>
                  );
                }

                return (
                  <CommandItem
                    key={action.label}
                    // Disable with classname instead of disabled prop
                    // otherwise the tooltip doesn't work
                    className={cn(action.disabled && "opacity-50!")}
                    onSelect={() => {
                      if (action.disableClick || action.disabled) {
                        return;
                      }
                      closePopover(action.handle);
                    }}
                    variant={action.variant}
                  >
                    {body}
                  </CommandItem>
                );
              })}
            </CommandGroup>
            {i < visibleActions.length - 1 && <CommandSeparator />}
          </Fragment>
        ))}
      </CommandList>
    </Command>
  );
}

export const CellActionsDropdown = React.memo(
  React.forwardRef(CellActionsDropdownInternal),
);

export const ConnectionCellActionsDropdown = React.memo(
  ({ children, cellId }: PropsWithChildren<{ cellId: CellId }>) => {
    const state = useAtomValue(
      useMemo(() => cellFocusDetailsAtom(cellId), [cellId]),
    );

    if (!state) {
      return null;
    }

    return (
      <CellActionsDropdown showTooltip={false} {...state}>
        {children}
      </CellActionsDropdown>
    );
  },
);
ConnectionCellActionsDropdown.displayName = "ConnectionCellActionsDropdown";
