/* Copyright 2026 Marimo. All rights reserved. */

import type { NotebookResource } from "@marimo-team/client";
import {
  type AnalysisEventOutput,
  AnalysisMessage,
  type AnalysisOutput as Analysis,
  Etag,
  NotebookId,
} from "@marimo-team/client/protocol";

const AnalysisRevision = AnalysisMessage.omit({ analysis: true }).extend({
  notebook_id: NotebookId,
  previous_etag: Etag,
  document_etag: Etag,
});

/** Restore the full analysis event using the cells from its base revision. */
export function expandAnalysisRevision(
  previous: Analysis | null,
  frame: { id?: string; data: unknown },
): AnalysisEventOutput {
  const { notebook_id, previous_etag, document_etag, request_id, time } =
    AnalysisRevision.parse(frame.data);
  if (
    previous?.notebook_id !== notebook_id ||
    previous.document_etag !== previous_etag
  ) {
    throw new Error("Analysis revision does not match the replica's analysis");
  }
  return {
    event: "analysis",
    id: frame.id,
    data: { analysis: { ...previous, document_etag }, request_id, time },
  };
}

export const analysis: NotebookResource<Analysis | null, "analysis"> = {
  initial: null,
  on: { analysis: (_state, { data }) => data.analysis },
};
