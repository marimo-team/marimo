/* Copyright 2026 Marimo. All rights reserved. */

import type * as Protocol from "@marimo-team/client/protocol";
import { describe, expect, test } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { cellId, runId } from "@/__tests__/branded";
import { CONFIG } from "@/core/notebook/document/__tests__/fixtures";
import {
  type CellExecutionInputs,
  cellExecutionView,
} from "@/core/executions/select";

for (const count of [500, 2000]) {
  const ids = Array.from({ length: count }, (_, i) => cellId(`cell-${i}`));
  const run: Protocol.RunOutput = {
    id: runId("run-all"),
    notebook_id: "notebook",
    runtime_id: "runtime",
    origin: { kind: "cells", cell_ids: ids },
    created_at: "2026-10-01T09:20:00Z",
    state: { status: "queued" },
  };
  const empty = MockExecutions.inputs([]);
  const inputs: CellExecutionInputs = {
    ...empty,
    cells: new Map(ids.map((id) => [id, { config: CONFIG }])),
    executions: { ...empty.executions, runs: new Map([[run.id, run]]) },
  };

  describe(`${count} cells in an unplanned run`, () => {
    test("read every cell view", async ({ bench }) => {
      for (const id of ids) {
        expect(cellExecutionView(inputs, id).status).toBe("queued");
      }
      await bench("read every cell view", () => {
        for (const id of ids) {
          cellExecutionView(inputs, id);
        }
      }).run({ time: 500, warmupTime: 200, iterations: 100 });
    });
  });
}
