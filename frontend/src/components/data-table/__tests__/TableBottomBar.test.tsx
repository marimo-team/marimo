/* Copyright 2026 Marimo. All rights reserved. */
"use no memo";

import { getCoreRowModel, useReactTable } from "@tanstack/react-table";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { CellSelectionProvider } from "../range-focus/provider";
import { TableBottomBar } from "../TableBottomBar";

function renderWithTable(opts: {
  totalColumns: number;
  hiddenColumns?: string[];
  selected?: Record<string, boolean>;
}) {
  const Wrapper = () => {
    const table = useReactTable({
      data: opts.selected ? [{ col0: "apple" }] : [],
      rowCount: opts.selected ? 2 : 0,
      manualPagination: true,
      columns: Array.from({ length: opts.totalColumns }, (_, i) => ({
        id: `col${i}`,
        enableHiding: true,
      })),
      getCoreRowModel: getCoreRowModel(),
      locale: "en-US",
      state: {
        rowSelection: opts.selected ?? {},
        columnVisibility: Object.fromEntries(
          (opts.hiddenColumns ?? []).map((c) => [c, false]),
        ),
      },
    });

    return (
      <TableBottomBar
        pagination={false}
        getRowIds={async () => ({
          row_ids: [0, 2],
          all_rows: false,
          error: null,
        })}
        totalColumns={opts.totalColumns}
        table={table}
      />
    );
  };

  return render(
    <TooltipProvider>
      <CellSelectionProvider>
        <Wrapper />
      </CellSelectionProvider>
    </TooltipProvider>,
  );
}

describe("TableBottomBar — hidden column count", () => {
  it("offers all matches even if there are as many selected rows outside the filter", async () => {
    renderWithTable({ totalColumns: 1, selected: { 0: true, 1: true } });
    expect(await screen.findByText("Select all 2")).toBeInTheDocument();
  });
  it("does not render '(n hidden)' when no columns are hidden", () => {
    renderWithTable({ totalColumns: 3 });
    expect(screen.queryByText(/hidden/)).toBeNull();
  });

  it("renders 'X visible (n hidden)' when columns are hidden", () => {
    renderWithTable({ totalColumns: 3, hiddenColumns: ["col1"] });
    expect(screen.getByText(/2 visible/)).toBeInTheDocument();
    expect(screen.getByText(/\(1 hidden\)/)).toBeInTheDocument();
  });

  it("renders '(n hidden)' as inert text, not a button", () => {
    renderWithTable({ totalColumns: 3, hiddenColumns: ["col1"] });
    const suffix = screen.getByText(/\(1 hidden\)/);
    expect(suffix.tagName).toBe("SPAN");
    expect(suffix.closest("button")).toBeNull();
  });
});
