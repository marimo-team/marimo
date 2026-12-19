/* Copyright 2026 Marimo. All rights reserved. */

import { fixtureEvents } from "../../notebook/replica/__tests__/fixtures";
import { emptySnapshot } from "../../transports/static";

export const events = fixtureEvents("notebook-events.sse");
export const liveCells = events.flatMap((event) =>
  event.event === "cell" ? [event.data.cell] : [],
);
const cells = liveCells.map((cell) => ({ ...cell, etag: "embedded" }));
const base = emptySnapshot("embedded");
export const snapshot = {
  ...base,
  cells,
  document: { ...base.document, order: cells.map((cell) => cell.id) },
};
