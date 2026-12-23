/* Copyright 2026 Marimo. All rights reserved. */

import type { Table } from "@tanstack/react-table";
import { isRecord } from "@/utils/records";
import { SELECT_COLUMN_ID } from "../types";
import { getClipboardContent, getRawValue } from "../utils";
import type { SelectedCell } from "./atoms";

interface ClipboardCell {
  text: string;
  html?: string;
  geometry?: { name: string; index: number };
}

function cellText(cell: ClipboardCell, values?: unknown[]): string {
  if (cell.geometry) {
    const { name, index } = cell.geometry;
    const row = values?.[index];
    if (isRecord(row) && typeof row[name] === "string") {
      return row[name];
    }
  }
  return cell.text;
}

/** Snapshot the visible cells before a page change can replace the table rows. */
export function getCellValues<TData>(
  table: Table<TData>,
  selectedCellIds: Set<string>,
) {
  const rows = new Map<string, ClipboardCell[]>();
  const load = table.options.meta?.loadGeometry;
  const requested = new Map<string, number[]>();
  let hasHtml = false;

  for (const cellId of selectedCellIds) {
    const { rowId, columnId } = getRowAndColumnId(cellId);
    if (columnId === SELECT_COLUMN_ID) {
      continue;
    }
    const row = table.getRow(rowId);
    if (!row) {
      continue;
    }
    const cell: ClipboardCell = getClipboardContent(
      getRawValue(table, row.index, columnId),
      row.getValue(columnId),
    );
    const meta = table.getColumn(columnId)?.columnDef.meta;
    if (load && meta?.dataType === "geometry") {
      const name = meta.sourceName ?? columnId;
      const indices = requested.get(name) ?? [];
      indices.push(row.index);
      requested.set(name, indices);
      cell.geometry = { name, index: row.index };
    }
    hasHtml ||= Boolean(cell.html);
    const cells = rows.get(rowId) ?? [];
    cells.push(cell);
    rows.set(rowId, cells);
  }

  const rowValues = [...rows.values()];
  const toText = (values?: unknown[]) =>
    rowValues
      .map((cells) => cells.map((cell) => cellText(cell, values)).join("\t"))
      .join("\n");
  const toHtml = (values?: unknown[]) => {
    const htmlTableRows = rowValues
      .map(
        (cells) =>
          `<tr>${cells.map((cell) => `<td>${cell.html ?? escapeHtml(cellText(cell, values))}</td>`).join("")}</tr>`,
      )
      .join("");
    return `<table>${htmlTableRows}</table>`;
  };

  if (load && requested.size > 0) {
    const values = load(Object.fromEntries(requested));
    return {
      text: values.then(toText),
      html: hasHtml ? values.then(toHtml) : undefined,
    };
  }
  return { text: toText(), html: hasHtml ? toHtml() : undefined };
}

function escapeHtml(str: string): string {
  const div = document.createElement("div");
  div.textContent = str;
  return div.innerHTML;
}

/**
 * Count selected cells excluding the select checkbox column.
 */
export function countDataCellsInSelection(
  selectedCellIds: Set<string>,
): number {
  let count = 0;
  for (const cellId of selectedCellIds) {
    if (getRowAndColumnId(cellId).columnId !== SELECT_COLUMN_ID) {
      count += 1;
    }
  }
  return count;
}

/**
 * Extract numeric values from the selected cells. Only finite numbers and
 * non-empty numeric strings (e.g. "42", "3.14", "0") are included. Skips select
 * checkbox column, missing cells, and all other types (boolean, null, etc.).
 */
export function getNumericValuesFromSelectedCells<TData>(
  table: Table<TData>,
  selectedCellIds: Set<string>,
): number[] {
  const numericValues: number[] = [];
  for (const cellId of selectedCellIds) {
    const { rowId, columnId } = getRowAndColumnId(cellId);
    if (columnId === SELECT_COLUMN_ID) {
      continue;
    }
    const row = table.getRow(rowId);
    if (!row) {
      continue;
    }

    if (table.getColumn(columnId)?.columnDef.meta?.dataType === "geometry") {
      continue;
    }
    const value =
      getRawValue(table, row.index, columnId) ?? row.getValue(columnId);

    // Only accept numbers and strings
    // Skip booleans, null, etc.
    let num: number;
    if (typeof value === "number") {
      num = value;
    } else if (typeof value === "string") {
      if (value.trim() === "") {
        continue;
      }
      num = Number(value);
    } else {
      continue;
    }

    // Skip NaN and Infinity
    if (Number.isFinite(num)) {
      numericValues.push(num);
    }
  }
  return numericValues;
}

/**
 * Get the cell ids between two cells.
 */
export function getCellsBetween<TData>(
  table: Table<TData>,
  startCell: SelectedCell,
  endCell: SelectedCell,
): string[] {
  const startRow = table.getRow(startCell.rowId);
  const endRow = table.getRow(endCell.rowId);

  if (!startRow || !endRow) {
    return [];
  }

  const startRowIdx = startRow.index;
  const endRowIdx = endRow.index;
  const startColumnIdx = table.getColumn(startCell.columnId)?.getIndex();
  const endColumnIdx = table.getColumn(endCell.columnId)?.getIndex();

  if (startColumnIdx === undefined || endColumnIdx === undefined) {
    return [];
  }

  const minRow = Math.min(startRowIdx, endRowIdx);
  const maxRow = Math.max(startRowIdx, endRowIdx);
  const minCol = Math.min(startColumnIdx, endColumnIdx);
  const maxCol = Math.max(startColumnIdx, endColumnIdx);

  // Pre-allocate array with known size
  const result: string[] = [];
  const totalCells = (maxRow - minRow + 1) * (maxCol - minCol + 1);
  result.length = totalCells;
  let resultIndex = 0;

  const columnIds = table.getAllColumns().map((col) => col.id);
  const rows = table.getRowModel().rows;

  for (let i = minRow; i <= maxRow; i++) {
    const row = rows[i];
    const rowId = row.id;

    for (let j = minCol; j <= maxCol; j++) {
      const columnId = columnIds[j];
      result[resultIndex++] = getCellId(rowId, columnId);
    }
  }

  // Trim any unused slots
  result.length = resultIndex;
  return result;
}

/**
 * By default, the cell id is the row id and the column id separated by an underscore.
 * https://tanstack.com/table/latest/docs/guide/cells#cell-ids
 */
function getCellId(rowId: string, columnId: string) {
  return `${rowId}_${columnId}`;
}

function getRowAndColumnId(cellId: string) {
  const sepIdx = cellId.indexOf("_");
  const rowId = cellId.slice(0, sepIdx);
  const columnId = cellId.slice(sepIdx + 1);
  return { rowId, columnId };
}
