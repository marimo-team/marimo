/* Copyright 2026 Marimo. All rights reserved. */

import type { Analysis } from "@marimo-team/client/protocol";
import { expect, it } from "vitest";
import { SessionFrameDecoder } from "../session-frames";

it.each([4, 500])(
  "reuses all %i cell analyses on revision-only updates",
  (size) => {
    const decoder = new SessionFrameDecoder();
    const cells = Object.fromEntries(
      Array.from({ length: size }, (_, i) => [
        String(i),
        { defs: [], refs: [], diagnostics: [] },
      ]),
    );
    const base: Analysis = { notebook_id: "n", document_etag: "first", cells };
    const updated: Analysis = { ...base, document_etag: "next", cells: {} };
    const records: Analysis[] = [];
    decoder.decode(
      [
        { event: "analysis", data: { analysis: base } },
        { event: "analysis.patch", removed: [], data: { analysis: updated } },
      ],
      (event) => {
        if (event.event === "analysis") {
          records.push(event.data.analysis);
        }
      },
    );
    expect(records.map((record) => record.document_etag)).toEqual([
      "first",
      "next",
    ]);
    expect(records[1].cells).toBe(cells);
  },
);
