/* Copyright 2026 Marimo. All rights reserved. */
// @vitest-environment jsdom

import { createStore } from "jotai/vanilla";
import { expect, it, onTestFinished } from "vitest";
import { mockAnimationFrames } from "@/__mocks__/animation-frames";
import { MockExecutions, type ExecutionEntries } from "@/__mocks__/executions";
import { runId } from "@/__tests__/branded";
import {
  cell,
  document,
  withCells,
} from "@/core/notebook/document/__tests__/fixtures";
import { followRunHistory } from "../run-history-store";

function setup() {
  const advanceFrame = mockAnimationFrames();
  const store = createStore();
  const replica = MockExecutions.seed(store, []);
  const lifetime = new AbortController();
  onTestFinished(() => lifetime.abort());
  const history = followRunHistory(store, replica, lifetime.signal);
  return {
    store,
    replica,
    advanceFrame,
    read: () => store.get(history),
    report: (...entries: ExecutionEntries) =>
      store.set(
        replica.executionsAtom,
        MockExecutions.inputs(entries).executions,
      ),
  };
}

it("keeps executions retired between frames through a reconnect to the same notebook", () => {
  const { store, replica, advanceFrame, read, report } = setup();
  const record = MockExecutions.completed("c1");
  const id = record.run_id!;
  report(record);
  report();
  expect(read().has(id)).toBe(false);
  advanceFrame();
  const retained = read().get(id)!;
  expect(retained.executions.get(record.id)?.record).toEqual(record);

  store.set(replica.notebookAtom, null);
  store.set(replica.notebookAtom, MockExecutions.notebook());
  advanceFrame();
  expect(read().get(id)).toBe(retained);

  store.set(
    replica.notebookAtom,
    MockExecutions.notebook("different-notebook"),
  );
  advanceFrame();
  expect(read().size).toBe(0);
});

it("keeps published rows stable and the source an execution ran across edits and reruns", () => {
  const { store, replica, advanceFrame, read, report } = setup();
  const doc = document();
  const queued = {
    ...MockExecutions.queued("c1"),
    code_fingerprint: "c1-hash",
  };
  const id = queued.run_id!;
  report(queued, { ...MockExecutions.completed("c2"), run_id: null });
  // A snapshot can report executions before it confirms the document.
  store.set(replica.shownDocumentAtom, doc);
  advanceFrame();
  const published = read();
  const original = published.get(id)!.executions;
  const done = { ...queued, state: MockExecutions.failed("c1").state };
  const rerun = { ...MockExecutions.running("c1"), code_fingerprint: "edited" };
  store.set(
    replica.shownDocumentAtom,
    withCells(doc, {
      c1: cell("c1", "x = 2", { code_fingerprint: "edited" }),
    }),
  );
  report(done);
  report(rerun);
  expect(read()).toBe(published);
  advanceFrame();
  expect([...read().keys()]).toEqual([id]);
  expect([...original.values()]).toEqual([{ record: queued, source: "x = 1" }]);
  expect([...read().get(id)!.executions.values()]).toEqual([
    { record: done, source: "x = 1" },
    { record: rerun, source: "x = 2" },
  ]);
});

it("keeps the newest 200 runs when the stream still reports older executions", () => {
  const { report, read, advanceFrame } = setup();
  const records = Array.from({ length: 201 }, (_, i) => ({
    ...MockExecutions.completed(`c${i}`),
    run_id: runId(String(i)),
    created_at: new Date(i * 1000).toISOString(),
  }));
  report(...records);
  advanceFrame();
  const history = read();
  expect([...history.keys()]).toEqual(
    records
      .slice(1)
      .toReversed()
      .map((record) => record.run_id),
  );
  report(records[0]);
  advanceFrame();
  expect(read()).toBe(history);
});
