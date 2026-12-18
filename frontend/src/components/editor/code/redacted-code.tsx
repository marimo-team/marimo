/* Copyright 2026 Marimo. All rights reserved. */

/** Indicate that the host withheld the source for a cell. */
export function RedactedCode() {
  return <code aria-label="Source withheld">{"<redacted>"}</code>;
}
