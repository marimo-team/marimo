/* Copyright 2026 Marimo. All rights reserved. */

import type { CellLog } from "./logs";

export type CellLogChunks = readonly (readonly CellLog[])[];
export const LOG_CHUNK_SIZE = 128;

/** Full chunks stay shared with previous notebook snapshots. */
export function appendCellLogs(
  chunks: CellLogChunks,
  logs: readonly CellLog[],
): CellLogChunks {
  if (logs.length === 0) {
    return chunks;
  }
  const next = [...chunks];
  const last = next.at(-1);
  let offset = 0;
  if (last && last.length < LOG_CHUNK_SIZE) {
    const tail = [...last];
    while (offset < logs.length && tail.length < LOG_CHUNK_SIZE) {
      tail.push(logs[offset]);
      offset++;
    }
    next[next.length - 1] = tail;
  }
  for (; offset < logs.length; offset += LOG_CHUNK_SIZE) {
    next.push(logs.slice(offset, offset + LOG_CHUNK_SIZE));
  }
  return next;
}
