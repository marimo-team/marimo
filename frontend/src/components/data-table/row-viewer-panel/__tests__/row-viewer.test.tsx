/* Copyright 2026 Marimo. All rights reserved. */

import { act, fireEvent, render, screen } from "@testing-library/react";
import { Provider } from "jotai";
import { describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { GetRowResult } from "@/plugins/impl/DataTablePlugin";
import { Deferred } from "@/utils/Deferred";
import type { FieldTypesWithExternalType } from "../../types";
import { RowViewerPanel } from "../row-viewer";

const renderWithProviders = (component: React.ReactNode) => {
  return render(component, {
    wrapper: ({ children }) => (
      <TooltipProvider>
        <Provider>{children}</Provider>
      </TooltipProvider>
    ),
  });
};

describe("RowExpandedPanel", () => {
  it("preserves Space activation on navigation buttons", async () => {
    const select = vi.fn();
    const navigate = vi.fn();
    renderWithProviders(
      <RowViewerPanel
        rowIdx={0}
        setRowIdx={navigate}
        totalRows={2}
        fieldTypes={[["name", ["string", "string"]]]}
        getRow={async () => ({ row: { name: "Alice" }, rowId: "0" })}
        isSelectable={true}
        rowSelection={{}}
        handleRowSelectionChange={select}
      />,
    );
    await screen.findByText("Alice");
    const next = screen.getByRole("button", { name: "Next row" });
    expect(fireEvent.keyDown(next, { key: " " })).toBe(true);
    expect(select).not.toHaveBeenCalled();
    fireEvent.click(next);
    expect(navigate).toHaveBeenCalledExactlyOnceWith(1);
  });

  const mockFieldTypes: FieldTypesWithExternalType = [
    ["name", ["string", "string"]],
    ["age", ["number", "number"]],
  ];

  const mockGetRow = vi
    .fn()
    .mockImplementation((rowIdx: number): Promise<GetRowResult> => {
      const mockData = [
        { name: "John", age: 30 },
        { name: "Jane", age: 25 },
        { name: "Alice", age: 35 },
      ];
      return Promise.resolve({ row: mockData[rowIdx], rowId: String(rowIdx) });
    });

  const mockSetRowIdx = vi.fn();

  it("renders data in row viewer panel", async () => {
    renderWithProviders(
      <RowViewerPanel
        rowIdx={0}
        setRowIdx={mockSetRowIdx}
        totalRows={3}
        fieldTypes={mockFieldTypes}
        getRow={mockGetRow}
        isSelectable={true}
        rowSelection={{}}
        handleRowSelectionChange={() => {
          // NO-OP
        }}
      />,
    );

    // Wait for the data to load
    expect(await screen.findByText("John")).toBeInTheDocument();
    expect(await screen.findByText("30")).toBeInTheDocument();
  });

  it("renders pandas timedelta NaT as a sentinel", async () => {
    renderWithProviders(
      <RowViewerPanel
        rowIdx={0}
        setRowIdx={mockSetRowIdx}
        totalRows={1}
        fieldTypes={[["duration", ["string", "timedelta64[us]"]]]}
        getRow={async () => ({ row: { duration: "NaT" }, rowId: "0" })}
        isSelectable={false}
        rowSelection={{}}
      />,
    );

    expect(await screen.findByLabelText("Not a Time")).toBeInTheDocument();
  });

  it("blocks selection while the same position loads a new result or has no row", async () => {
    const select = vi.fn();
    const pending = new Deferred<GetRowResult>();
    const view = (getRow: () => Promise<GetRowResult>) => (
      <RowViewerPanel
        rowIdx={0}
        setRowIdx={mockSetRowIdx}
        totalRows={1}
        fieldTypes={mockFieldTypes}
        getRow={getRow}
        isSelectable={true}
        rowSelection={{ "1": true }}
        handleRowSelectionChange={select}
      />
    );
    const { rerender } = renderWithProviders(
      view(async () => ({ row: { name: "elm" }, rowId: "1" })),
    );
    await screen.findByText("elm");
    const checkbox = screen.getByLabelText("Select");
    const position = screen.getByText("Row 1 of 1 row");
    expect(checkbox).toBeChecked();
    fireEvent.keyDown(position, { key: " " });
    expect(select).toHaveBeenCalledOnce();
    select.mockClear();

    rerender(view(() => pending.promise));
    expect(checkbox).toBeDisabled();
    fireEvent.keyDown(position, { key: " " });
    await act(async () => pending.resolve(null));
    expect(screen.getByText("No row available.")).toBeInTheDocument();
    expect(checkbox).toBeDisabled();
    fireEvent.keyDown(position, { key: " " });
    expect(select).not.toHaveBeenCalled();
  });
});
