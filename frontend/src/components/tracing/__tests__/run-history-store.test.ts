/* Copyright 2026 Marimo. All rights reserved. */
// @vitest-environment jsdom

import type { NotebookTransport } from "@marimo-team/client";
import type * as Protocol from "@marimo-team/client/protocol";
import { createStore } from "jotai/vanilla";
import { expect, it, onTestFinished, vi } from "vitest";
import { mockAnimationFrames } from "@/__mocks__/animation-frames";
import { MockExecutions } from "@/__mocks__/executions";
import { runId } from "@/__tests__/branded";
import {
  cell,
  document,
  withCells,
} from "@/core/notebook/document/__tests__/fixtures";
import {
  createReplicaFrame,
  createNotebookReplica,
} from "@/core/notebook/replica";
import {
  followRunHistory,
  runHistoryAtom,
  type RunHistory,
  retainRuns,
} from "../run-history-store";
import {
  fakeBackend,
  fixtureMessages,
} from "@/core/notebook/replica/__tests__/fixtures";

const EMPTY: RunHistory = new Map();

function reported(
  records: readonly Protocol.ExecutionOutput[],
  runs: readonly Protocol.RunOutput[] = [],
) {
  return {
    runs: new Map(runs.map((run) => [run.id, run])),
    executions: new Map(records.map((record) => [record.id, { record }])),
  };
}

async function setup() {
  const advanceFrame = mockAnimationFrames();
  const store = createStore();
  const replica = createNotebookReplica(store);
  const lifetime = new AbortController();
  onTestFinished(() => lifetime.abort());
  const { signal } = lifetime;
  createReplicaFrame(store, replica, {
    signal,
    onPublish: followRunHistory(store, replica, { signal }),
  });
  let receive!: Parameters<NotebookTransport>[1]["message"];
  onTestFinished(
    replica.connect(
      fakeBackend({
        transport: ({ signal }, handlers) =>
          new Promise<void>((resolve) => {
            receive = handlers.message;
            handlers.open();
            signal.addEventListener("abort", () => resolve(), { once: true });
          }),
      }),
      { onNotification: vi.fn() },
    ),
  );
  await vi.waitFor(() => expect(receive).toBeDefined());
  const snapshot = fixtureMessages("notebook-events.sse");
  snapshot.forEach(receive);
  advanceFrame();
  return { advanceFrame, store, receive, replica, snapshot };
}

it("keeps a run the host removes between frames, through a reset, until another notebook replaces it", async () => {
  const { advanceFrame, store, receive, replica, snapshot } = await setup();
  fixtureMessages("run-cells.sse").forEach(receive);
  const records = store.get(replica.executionsAtom);
  const record = records.executions.get("e12")!.record;
  const run = records.runs.get(record.run_id!)!;
  const time = "2026-10-01T09:21:00Z";
  receive({ event: "execution.removed", data: { id: record.id, time } });
  receive({ event: "run.removed", data: { id: run.id, time } });
  expect(store.get(replica.executionsAtom).executions.has(record.id)).toBe(
    false,
  );
  expect(store.get(runHistoryAtom).has(run.id)).toBe(false);
  advanceFrame();
  const retained = store.get(runHistoryAtom).get(run.id)!;
  expect(retained.run).toBe(run);
  expect(retained.executions.get(record.id)).toEqual({
    record,
    source: "x = 21",
  });

  receive({ event: "reset", data: {} });
  snapshot.forEach(receive);
  advanceFrame();
  expect(store.get(runHistoryAtom).get(run.id)).toBe(retained);

  receive({ event: "reset", data: {} });
  receive({
    event: "notebook",
    data: {
      notebook: {
        id: "different-notebook",
        project_id: "p1",
        path: null,
        name: "Different notebook",
        operations: [],
        modified_at: null,
      },
    },
  });
  receive({ event: "ready", id: "200", data: {} });
  advanceFrame();
  expect(store.get(runHistoryAtom).size).toBe(0);
});

it("keeps a published run's executions stable across later frames", async () => {
  const { store, receive, advanceFrame } = await setup();
  const [run, first, second, ...updates] = fixtureMessages("run-cells.sse");
  receive(run);
  receive(first);
  advanceFrame();

  const published = store.get(runHistoryAtom);
  const id = runId("run-cells");
  const members = published.get(id)!.executions;
  receive(second);
  updates.forEach(receive);
  expect(store.get(runHistoryAtom)).toBe(published);
  advanceFrame();

  const latest = store.get(runHistoryAtom).get(id)!;
  expect([...members.keys()]).toEqual(["e12"]);
  expect(members.get("e12")?.record.state.status).toBe("queued");
  expect([...latest.executions.keys()]).toEqual(["e12", "e13"]);
  expect(latest.executions.get("e12")?.record.state.status).toBe("completed");
});

it("replaces an execution's record and keeps the source it ran across edits and reruns", () => {
  const doc = document();
  const queued = {
    ...MockExecutions.queued("c1"),
    code_fingerprint: "c1-hash",
  };
  const done = { ...queued, state: MockExecutions.failed("c1").state };
  const edited = withCells(doc, {
    c1: cell("c1", "x = 2", { code_fingerprint: "edited" }),
  });
  const rerun = { ...MockExecutions.running("c1"), code_fingerprint: "edited" };
  const unowned = { ...MockExecutions.completed("c2"), run_id: null };

  // A snapshot reports executions before it confirms the document.
  let history = retainRuns(EMPTY, reported([queued, unowned]), null, 2);
  history = retainRuns(history, reported([queued]), doc, 2);
  history = retainRuns(history, reported([done]), edited, 2);
  history = retainRuns(history, reported([rerun]), edited, 2);
  expect([...history.keys()]).toEqual([queued.run_id]);
  const run = history.get(queued.run_id!)!;
  expect(run.createdAt).toBe(queued.created_at);
  expect([...run.executions]).toEqual([
    [queued.id, { record: done, source: "x = 1" }],
    [rerun.id, { record: rerun, source: "x = 2" }],
  ]);
  expect(retainRuns(history, reported([rerun]), edited, 2)).toBe(history);
});

it("keeps the newest runs in order and ignores an evicted run the stream still reports", () => {
  const sample = MockExecutions.completed("cell");
  const records = Array.from({ length: 4 }, (_, i) => ({
    ...sample,
    id: `e${i}`,
    run_id: runId(String(i)),
    created_at: new Date(i * 1000).toISOString(),
  }));
  // A snapshot can report old executions before newer ones.
  const history = retainRuns(EMPTY, reported(records), null, 3);
  expect([...history.keys()]).toEqual(["3", "2", "1"]);
  expect(retainRuns(history, reported(records), null, 3)).toBe(history);
});
