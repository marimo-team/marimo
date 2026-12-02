/* Copyright 2026 Marimo. All rights reserved. */

import { createNotebookReducer } from "@marimo-team/client";
import { fixtureEvents } from "@/core/notebook/replica/__tests__/fixtures";
import { executions } from "@/core/notebook/replica/resources/executions";
import { document as documentResource } from "@/core/notebook/replica/resources/document";
import { createStore } from "jotai";
import { describe, expect, it, vi, onTestFinished } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { cellId, runId } from "@/__tests__/branded";
import type * as Protocol from "@marimo-team/client/protocol";
import {
  document as documentOf,
  withCells,
} from "@/core/notebook/document/__tests__/fixtures";
import type { Executions } from "@/core/notebook/replica";
import {
  acceptRun,
  cellExecutionInputsAtom,
  cellExecutionAtom,
  cellOutputAtom,
  cellOutputsAtom,
  scratchOutputAtom,
  cellOutputInputsAtom,
  cellOutlineAtom,
  cellFreshnessForAtom,
  releaseCellOutputAtoms,
  notebookQueuedOrRunningCountAtom,
  requestRun,
  type RunRequest,
  withdrawRequest,
} from "../atoms";
import { cellExecutionView } from "../select";

import * as selection from "../select";
import * as output from "../output";
import * as freshness from "../freshness";

const C1 = cellId("c1");
const C2 = cellId("c2");

type Store = ReturnType<typeof createStore>;

function run(
  cells: Protocol.CellId[],
  status: Protocol.RunState["status"] = "queued",
  id = "run-1",
): Protocol.RunOutput {
  return {
    id: runId(id),
    notebook_id: "n1",
    runtime_id: "r1",
    origin: { kind: "cells", cell_ids: cells },
    created_at: "2026-10-01T09:20:00Z",
    state:
      status === "completed"
        ? {
            status,
            started_at: null,
            completed_at: "2026-10-01T09:20:02Z",
            outcome: { kind: "succeeded" },
          }
        : status === "running"
          ? { status, started_at: "2026-10-01T09:20:01Z" }
          : { status },
  };
}

function withRuns(
  executions: Executions,
  runs: Protocol.RunOutput[],
): Executions {
  return { ...executions, runs: new Map(runs.map((r) => [r.id, r])) };
}

/** A store whose replica shows the two-cell fixture document. */
function shown() {
  const store = createStore();
  const replica = MockExecutions.seed(store, [], null, documentOf());
  return { store, replica };
}

function request(store: Store, cells: Protocol.CellId[]): RunRequest {
  const made = requestRun(store, cells);
  if (made === null) {
    throw new Error("no notebook is shown");
  }
  return made;
}

function statusOf(store: Store, id = C1) {
  return cellExecutionView(store.get(cellExecutionInputsAtom), id).status;
}

function requested(store: Store) {
  return [...store.get(cellExecutionInputsAtom).requested];
}

describe("requestRun", () => {
  it("reads the cells as queued until the request is withdrawn", () => {
    const { store } = shown();
    const made = request(store, [C1, C2]);
    expect(statusOf(store, C1)).toBe("queued");
    expect(statusOf(store, C2)).toBe("queued");
    expect(store.get(notebookQueuedOrRunningCountAtom)).toBe(2);

    withdrawRequest(store, made);

    expect(statusOf(store, C1)).toBe("idle");
    expect(store.get(notebookQueuedOrRunningCountAtom)).toBe(0);
  });

  it("records nothing while no notebook is shown", () => {
    const store = createStore();
    const replica = MockExecutions.seed(store, [], null, documentOf());
    store.set(replica.notebookAtom, null);

    expect(requestRun(store, [C1])).toBeNull();
    expect(statusOf(store)).toBe("idle");
  });

  it("stops showing a requested cell that leaves the document", () => {
    const { store, replica } = shown();
    request(store, [C1]);
    expect(store.get(notebookQueuedOrRunningCountAtom)).toBe(1);

    store.set(replica.documentAtom, withCells(documentOf(), { c1: null }));

    expect(store.get(notebookQueuedOrRunningCountAtom)).toBe(0);
  });

  it("forgets requests when the notebook changes", () => {
    const { store, replica } = shown();
    request(store, [C1]);

    store.set(replica.notebookAtom, MockExecutions.notebook("n2"));

    expect(requested(store)).toEqual([]);
    expect(statusOf(store)).toBe("idle");
  });
});

describe("acceptRun", () => {
  it("hands the request over to the run once the stream shows it", () => {
    const { store, replica } = shown();
    const made = request(store, [C1]);
    acceptRun(store, made, run([C1]));
    expect(statusOf(store)).toBe("queued");
    expect(requested(store)).toEqual([C1]);

    // The response landed first, and the run event follows.
    const stream = store.get(replica.executionsAtom);
    store.set(replica.executionsAtom, withRuns(stream, [run([C1])]));
    expect(requested(store)).toEqual([]);
    expect(statusOf(store)).toBe("queued");
    expect(store.get(notebookQueuedOrRunningCountAtom)).toBe(1);

    // The run ends without ever planning the cell.
    store.set(
      replica.executionsAtom,
      withRuns(stream, [run([C1], "completed")]),
    );
    expect(statusOf(store)).toBe("idle");
    expect(store.get(notebookQueuedOrRunningCountAtom)).toBe(0);
  });

  it("hands over at once when the stream showed the run first", () => {
    const { store, replica } = shown();
    const made = request(store, [C1]);
    const stream = store.get(replica.executionsAtom);
    store.set(replica.executionsAtom, withRuns(stream, [run([C1])]));

    acceptRun(store, made, run([C1]));

    expect(requested(store)).toEqual([]);
    expect(statusOf(store)).toBe("queued");
  });

  it("leaves a later request for the same cell when an earlier run ends", () => {
    const { store, replica } = shown();
    const first = request(store, [C1]);
    const second = request(store, [C1]);
    acceptRun(store, first, run([C1]));

    const stream = store.get(replica.executionsAtom);
    store.set(replica.executionsAtom, withRuns(stream, [run([C1])]));
    expect(requested(store)).toEqual([C1]);
    store.set(
      replica.executionsAtom,
      withRuns(stream, [run([C1], "completed")]),
    );
    expect(statusOf(store)).toBe("queued");

    acceptRun(store, second, run([C1], "queued", "run-2"));
    store.set(
      replica.executionsAtom,
      withRuns(stream, [run([C1], "completed"), run([C1], "queued", "run-2")]),
    );
    expect(requested(store)).toEqual([]);
    expect(statusOf(store)).toBe("queued");

    store.set(
      replica.executionsAtom,
      withRuns(stream, [run([C1], "completed", "run-2")]),
    );
    expect(statusOf(store)).toBe("idle");
  });

  it("drops the request once the replica shows another notebook", () => {
    const { store, replica } = shown();
    const made = request(store, [C1]);
    acceptRun(store, made, run([C1]));

    store.set(replica.notebookAtom, MockExecutions.notebook("n2"));
    const stream = store.get(replica.executionsAtom);
    store.set(replica.executionsAtom, withRuns(stream, [run([C1])]));
    store.set(replica.notebookAtom, MockExecutions.notebook("n1"));

    expect(requested(store)).toEqual([]);
  });

  it("stops following a run once the replica changes", () => {
    const { store, replica } = shown();
    const made = request(store, [C1]);
    acceptRun(store, made, run([C1]));

    MockExecutions.seed(store, [], null, documentOf());
    request(store, [C1]);
    const stream = store.get(replica.executionsAtom);
    store.set(
      replica.executionsAtom,
      withRuns(stream, [run([C1], "completed")]),
    );

    expect(statusOf(store)).toBe("queued");
  });
});

it.each([25, 500])(
  "does not rebuild views for console-only updates with %s cells",
  (size) => {
    const store = createStore();
    const ids = Array.from({ length: size }, (_, i) => cellId(`cell-${i}`));
    const replica = MockExecutions.seed(
      store,
      ids.map((id) => MockExecutions.completed(id)),
      null,
      documentOf(),
    );
    const executionView = vi.spyOn(selection, "executionView");
    const resultOutput = vi.spyOn(output, "resultOutput");
    const freshnessOf = vi.spyOn(freshness, "freshnessOf");
    const scratchView = vi.spyOn(output, "scratchOutputView");
    onTestFinished(() => {
      vi.restoreAllMocks();
    });
    for (const id of ids) {
      for (const view of [
        cellExecutionAtom(id),
        cellOutputAtom(id),
        cellFreshnessForAtom(id),
      ]) {
        onTestFinished(store.sub(view, () => undefined));
      }
      onTestFinished(() => releaseCellOutputAtoms(id));
    }
    onTestFinished(store.sub(cellOutputsAtom, () => undefined));
    onTestFinished(store.sub(scratchOutputAtom, () => undefined));
    scratchView.mockClear();
    executionView.mockClear();
    resultOutput.mockClear();
    freshnessOf.mockClear();
    const before = store.get(replica.executionsAtom);
    const first = [...before.executions.values()][0];
    store.set(replica.executionsAtom, {
      ...before,
      executions: new Map(before.executions).set(first.record.id, {
        ...first,
        items: new Map(first.items),
      }),
    });
    expect(executionView).not.toHaveBeenCalled();
    expect(resultOutput).not.toHaveBeenCalled();
    expect(freshnessOf).not.toHaveBeenCalled();
    expect(scratchView).not.toHaveBeenCalled();
    const current = store.get(replica.executionsAtom);
    store.set(replica.executionsAtom, {
      ...current,
      executions: new Map(current.executions).set(first.record.id, {
        ...first,
        record: {
          ...first.record,
          state: { status: "running", started_at: "2026-10-01T09:20:13Z" },
        },
      }),
    });
    expect(executionView).toHaveBeenCalledTimes(1);
    expect(scratchView).not.toHaveBeenCalled();
  },
);

it("releases every per-cell atom and reconstructs it from current state", () => {
  const { store } = shown();
  const families = [
    cellExecutionAtom,
    cellOutputAtom,
    cellFreshnessForAtom,
    cellOutlineAtom,
  ];
  const before = families.map((family) => family(C1));
  const values = before.map((view) => store.get<unknown>(view));
  releaseCellOutputAtoms(C1);
  const after = families.map((family) => family(C1));
  after.forEach((view, index) => {
    expect(view).not.toBe(before[index]);
    expect(store.get<unknown>(view)).toEqual(values[index]);
  });
  releaseCellOutputAtoms(C1);
});

it("keeps mounted slices equivalent to the pure views throughout a stream", () => {
  const { store, replica } = shown();
  const ids = [C1, C2, cellId("c3")];
  for (const id of ids) {
    for (const view of [
      cellExecutionAtom(id),
      cellOutputAtom(id),
      cellFreshnessForAtom(id),
    ]) {
      onTestFinished(store.sub(view, () => undefined));
    }
    onTestFinished(() => releaseCellOutputAtoms(id));
  }
  const reducer = createNotebookReducer({
    executions,
    document: documentResource,
  });
  let state = reducer.initial;
  for (const event of [
    ...fixtureEvents("notebook-events.sse"),
    ...fixtureEvents("run-cells.sse"),
  ]) {
    state = reducer.reduce(state, event);
    const { executions, document } = state.resources;
    store.set(replica.documentAtom, document.current);
    store.set(replica.executionsAtom, executions);
    store.set(replica.resultsAtom, executions.results);
    const expectedFreshness = freshness.freshnessOf({
      cells: document.current?.cells ?? new Map(),
      executions,
      results: executions.results,
    });
    for (const id of ids) {
      expect(store.get(cellExecutionAtom(id))).toEqual(
        selection.cellExecutionView(store.get(cellExecutionInputsAtom), id),
      );
      expect(store.get(cellOutputAtom(id))).toEqual(
        output.cellOutputView(store.get(cellOutputInputsAtom), id),
      );
      const expected =
        document.current === null
          ? { sourceChanged: false, inputsChanged: false }
          : expectedFreshness(id);
      expect(store.get(cellFreshnessForAtom(id))).toEqual(expected);
    }
  }
});

it("shares scratch derivation across subscribers and observes results and failures", () => {
  const { store, replica } = shown();
  const derive = vi.spyOn(output, "scratchOutputView");
  onTestFinished(() => {
    derive.mockRestore();
  });
  const first = vi.fn();
  const second = vi.fn();
  onTestFinished(store.sub(scratchOutputAtom, first));
  onTestFinished(store.sub(scratchOutputAtom, second));
  derive.mockClear();
  const scratch = MockExecutions.inputs([
    MockExecutions.shown(null, { mimetype: "text/plain", data: "hello" }),
  ]).executions.scratch;
  store.set(replica.executionsAtom, (state) => ({ ...state, scratch }));
  expect(store.get(scratchOutputAtom)?.data).toBe("hello");
  expect(derive).toHaveBeenCalledTimes(1);
  expect(first).toHaveBeenCalledTimes(1);
  expect(second).toHaveBeenCalledTimes(1);
  store.set(replica.executionsAtom, (state) => ({
    ...state,
    scratchFailure: {
      runId: runId("failed-run"),
      message: "Disconnected",
      completedAt: MockExecutions.T1,
    },
  }));
  expect(store.get(scratchOutputAtom)?.data).toEqual([
    { type: "unknown", msg: "Disconnected", error_type: null },
  ]);
  expect(derive).toHaveBeenCalledTimes(2);
});

it("does not notify an unrelated cell during run transitions", () => {
  const { store, replica } = shown();
  const unrelated = vi.fn();
  const affected = vi.fn();
  onTestFinished(store.sub(cellExecutionAtom(C1), unrelated));
  onTestFinished(store.sub(cellExecutionAtom(C2), affected));
  onTestFinished(() => {
    releaseCellOutputAtoms(C1);
    releaseCellOutputAtoms(C2);
  });
  const before = store.get(cellExecutionAtom(C1));
  for (const status of ["queued", "running", "completed"] as const) {
    store.set(replica.executionsAtom, (state) =>
      withRuns(state, [run([C2], status)]),
    );
    expect(store.get(cellExecutionAtom(C2)).status).toBe(
      status === "completed" ? "idle" : "queued",
    );
    expect(store.get(cellExecutionAtom(C1))).toBe(before);
    expect(unrelated).not.toHaveBeenCalled();
  }
  expect(affected).toHaveBeenCalledTimes(2);
});
