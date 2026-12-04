/* Copyright 2026 Marimo. All rights reserved. */

import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { DuplicateGroup } from "@/hooks/useDuplicateShortcuts";
import { Functions } from "@/utils/functions";
import { DuplicateShortcutBanner } from "../duplicate-shortcut-banner";

describe("DuplicateShortcutBanner", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders distinct duplicate groups sharing the same key without React duplicate-key warnings", () => {
    const errorSpy = vi
      .spyOn(console, "error")
      .mockImplementation(Functions.NOOP);
    const duplicates: DuplicateGroup[] = [
      {
        key: "ctrl-k",
        actions: [
          { action: "global.commandPalette", name: "Show command palette" },
          { action: "cell.format", name: "Format cell" },
        ],
      },
      {
        key: "ctrl-k",
        actions: [
          { action: "completion.moveUp", name: "Move completion selection up" },
          {
            action: "completion.moveDown",
            name: "Move completion selection down",
          },
        ],
      },
    ];

    render(
      <TooltipProvider>
        <DuplicateShortcutBanner duplicates={duplicates} />
      </TooltipProvider>,
    );

    expect(screen.getByText("Show command palette")).toBeInTheDocument();
    expect(screen.getByText("Format cell")).toBeInTheDocument();
    expect(
      screen.getByText("Move completion selection up"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Move completion selection down"),
    ).toBeInTheDocument();
    expect(errorSpy).not.toHaveBeenCalled();
  });
});
