/* Copyright 2026 Marimo. All rights reserved. */
"use no memo";

import type { RowSelectionState, Table } from "@tanstack/react-table";
import { useAsyncData } from "@/hooks/useAsyncData";
import { useLocale } from "react-aria";
import { isStaticNotebook } from "@/core/static/static-state";
import type { GetRowIds } from "@/plugins/impl/DataTablePlugin";
import { cn } from "@/utils/cn";
import { Events } from "@/utils/events";
import { prettyNumber } from "@/utils/numbers";
import { Button } from "../ui/button";
import { toast } from "../ui/use-toast";
import { getColumnCountForDisplay } from "./hooks/use-column-visibility";
import { DataTablePagination, prettifyRowColumnCount } from "./pagination";
import { CellSelectionStats } from "./range-focus/cell-selection-stats";
import type { DataTableSelection } from "./types";

interface TableBottomBarProps<TData> {
  pagination: boolean;
  hasNextPage?: boolean;
  totalColumns: number;
  selection?: DataTableSelection;
  onRowSelectionChange?: (value: RowSelectionState) => void;
  table: Table<TData>;
  getRowIds?: GetRowIds;
  showPageSizeSelector?: boolean;
  tableLoading?: boolean;
  part?: string;
  className?: string;
}

export const TableBottomBar = <TData,>({
  pagination,
  hasNextPage,
  totalColumns,
  selection,
  onRowSelectionChange,
  table,
  getRowIds,
  showPageSizeSelector,
  tableLoading,
  part,
  className,
}: TableBottomBarProps<TData>) => {
  const { locale } = useLocale();
  // Pagination fetches each page via a kernel RPC, absent in static exports.
  const isStatic = isStaticNotebook();
  const handleSelectAllRows = (value: boolean) => {
    if (!onRowSelectionChange) {
      return;
    }

    // Clear all selections
    if (!value) {
      onRowSelectionChange({});
      return;
    }

    const selectAllRowsByIndex = () => {
      const allKeys = Array.from(
        { length: table.getRowCount() },
        (_, i) => [i, true] as const,
      );
      onRowSelectionChange(Object.fromEntries(allKeys));
    };

    if (!getRowIds) {
      selectAllRowsByIndex();
      return;
    }

    getRowIds({}).then((data) => {
      if (data.error) {
        toast({
          title: "Not available",
          description: data.error,
          variant: "danger",
        });
        return;
      }

      if (data.all_rows) {
        selectAllRowsByIndex();
      } else {
        onRowSelectionChange(
          Object.fromEntries(data.row_ids.map((id) => [id, true])),
        );
      }
    });
  };

  const { rowSelection } = table.getState();
  const numRows = table.getRowCount();
  const pageSelected = table.getIsAllPageRowsSelected();
  const selectedCount = Object.values(rowSelection).filter(Boolean).length;
  // A shared selection can include rows outside this view's filter.
  const checkMatches =
    pageSelected &&
    selectedCount >= numRows &&
    numRows > table.getRowModel().rows.length;
  const matches = useAsyncData(
    async () => (checkMatches && getRowIds ? getRowIds({}) : undefined),
    [checkMatches, getRowIds],
  );
  const renderTotal = () => {
    const { cellSelection } = table.getState();
    let selected = selectedCount;
    let isAllPageSelected = pageSelected;
    const ids = matches.status === "success" ? matches.data : undefined;
    let isAllSelected =
      numRows === table.getRowModel().rows.length ||
      (!getRowIds
        ? selected === numRows
        : ids &&
          !ids.error &&
          (ids.all_rows
            ? selected === numRows
            : ids.row_ids.every((id) => rowSelection[id])));

    const isCellSelection =
      selection === "single-cell" || selection === "multi-cell";
    if (isCellSelection) {
      selected = cellSelection.length;
      isAllPageSelected = false;
      isAllSelected = false;
    }

    if (isAllPageSelected && !isAllSelected) {
      return (
        <>
          <span>{prettyNumber(selected, locale)} selected</span>
          <Button
            size="xs"
            data-testid="select-all-button"
            variant="link"
            className="h-4 print:hidden"
            onMouseDown={Events.preventFocus}
            onClick={() => handleSelectAllRows(true)}
          >
            Select all {prettyNumber(numRows, locale)}
          </Button>
        </>
      );
    }

    if (selected) {
      return (
        <>
          <span>{prettyNumber(selected, locale)} selected</span>
          <Button
            size="xs"
            data-testid="clear-selection-button"
            variant="link"
            className="h-4 print:hidden"
            onMouseDown={Events.preventFocus}
            onClick={() => {
              if (!isCellSelection) {
                handleSelectAllRows(false);
              } else if (table.resetCellSelection) {
                table.resetCellSelection();
              }
            }}
          >
            Clear selection
          </Button>
        </>
      );
    }

    const { totalColumns: effectiveTotalColumns, hiddenColumns } =
      getColumnCountForDisplay(table, totalColumns);
    const { rowsAndColumns, hiddenSuffix } = prettifyRowColumnCount({
      numRows: hasNextPage === undefined ? table.getRowCount() : "too_many",
      totalColumns: effectiveTotalColumns,
      hiddenColumns,
      locale,
    });

    return (
      <span className="flex items-center gap-1">
        <span>{rowsAndColumns}</span>
        {hiddenSuffix && <span className="text-xs">{hiddenSuffix}</span>}
      </span>
    );
  };

  return (
    <div
      part={part}
      className={cn(
        "flex lg:grid lg:grid-cols-[1fr_auto_1fr] items-center shrink-0",
        className,
      )}
    >
      <div className="flex flex-col text-sm text-muted-foreground px-2 shrink-0">
        <div className="flex items-center gap-1">{renderTotal()}</div>
        <CellSelectionStats table={table} className="lg:hidden" />
      </div>
      <div className="ml-auto lg:ml-0 lg:justify-self-center flex items-center shrink-0">
        {pagination && !isStatic && (
          <DataTablePagination
            table={table}
            tableLoading={tableLoading}
            hasNextPage={hasNextPage}
            showPageSizeSelector={showPageSizeSelector}
          />
        )}
      </div>
      <div className="hidden lg:flex justify-end">
        <CellSelectionStats table={table} className="px-2" />
      </div>
    </div>
  );
};
