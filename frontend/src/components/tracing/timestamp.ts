/* Copyright 2026 Marimo. All rights reserved. */

/**
 * Parse an ISO timestamp as milliseconds since the Unix epoch, preserving
 * fractional milliseconds for ordering executions that start close together.
 */
export function parseHostTimestamp(timestamp: string): number;
/** Return Unix epoch milliseconds when a timestamp is present, or null when it is missing. */
export function parseHostTimestamp(timestamp: string | null): number | null;
export function parseHostTimestamp(timestamp: string | null): number | null {
  if (timestamp === null) {
    return null;
  }
  // Date.parse drops the host's sub-millisecond precision.
  const fraction = /\.\d{3}(\d+)/.exec(timestamp);
  return Date.parse(timestamp) + (fraction ? Number(`0.${fraction[1]}`) : 0);
}
