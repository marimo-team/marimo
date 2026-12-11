/* Copyright 2026 Marimo. All rights reserved. */
import { MenuIcon } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { Sheet, SheetContent, SheetTrigger } from "@/components/ui/sheet";
import { SidebarSlot } from "./sidebar-slot";

interface SheetMenuProps {
  /**
   * The maximum width of the sidebar when it is open.
   */
  openWidth: string;
}

export const SheetMenu = ({ openWidth }: SheetMenuProps) => {
  const [isOpen, setIsOpen] = useState(false);

  return (
    <Sheet open={isOpen} onOpenChange={setIsOpen}>
      <SheetTrigger className="lg:hidden" asChild={true}>
        <Button
          variant="ghost"
          className="bg-background"
          aria-label="Open sidebar"
        >
          <MenuIcon className="w-5 h-5" />
        </Button>
      </SheetTrigger>
      <SheetContent
        className="w-full px-3 h-full flex flex-col overflow-y-auto"
        style={{ maxWidth: openWidth }}
        side="left"
        onClick={(event) => {
          if (
            event.defaultPrevented ||
            event.button !== 0 ||
            event.metaKey ||
            event.ctrlKey ||
            event.shiftKey ||
            event.altKey
          ) {
            return;
          }
          // Plugin links live in shadow roots, which retarget event.target.
          const link = event.nativeEvent
            .composedPath()
            .find(
              (target): target is HTMLAnchorElement =>
                target instanceof HTMLAnchorElement &&
                target.hasAttribute("href"),
            );
          if (
            link &&
            !link.hasAttribute("download") &&
            (!link.getAttribute("target") ||
              link.getAttribute("target") === "_self")
          ) {
            setIsOpen(false);
          }
        }}
      >
        <SidebarSlot />
      </SheetContent>
    </Sheet>
  );
};
