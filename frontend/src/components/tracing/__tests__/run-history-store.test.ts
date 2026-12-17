/* Copyright 2026 Marimo. All rights reserved. */
// @vitest-environment jsdom

import { createStore } from "jotai/vanilla";
import { expect, it, onTestFinished, vi } from "vitest";
import { MockExecutions, type ExecutionEntries } from "@/__mocks__/executions";
import { runId } from "@/__tests__/branded";
import {
  cell,
  document,
  withCells,
} from "@/core/notebook/document/__tests__/fixtures";
import { followRunHistory } from "../run-history-store";

function setup() {
  const store = createStore();
  const replica = MockExecutions.seed(store, []);
  const lifetime = new AbortController();
  onTestFinished(() => lifetime.abort());
  const history = followRunHistory(store, replica, lifetime.signal);
  return {
    store,
    replica,
    read: () => store.get(history.historyAtom),
    origin: () => store.get(history.timeOriginAtom),
    report: (...entries: ExecutionEntries) =>
      store.set(
        replica.executionsAtom,
        MockExecutions.inputs(entries).executions,
      ),
  };
}

it("keeps retired executions through a reconnect to the same notebook", () => {
  const { store, replica, read, report } = setup();
  const record = MockExecutions.completed("c1");
  const id = record.run_id!;
  report(record);
  report();
  const retained = read().get(id)!;
  expect(retained.executions.get(record.id)?.record).toEqual(record);

  store.set(replica.notebookAtom, null);
  store.set(replica.notebookAtom, MockExecutions.notebook());
  expect(read().get(id)).toBe(retained);

  store.set(
    replica.notebookAtom,
    MockExecutions.notebook("different-notebook"),
  );
  expect(read().size).toBe(0);
});

it("keeps the original source across edits and reruns", () => {
  const { store, replica, read, report } = setup();
  const doc = document();
  const queued = {
    ...MockExecutions.queued("c1"),
    code_fingerprint: "c1-hash",
  };
  const id = queued.run_id!;
  report(queued, { ...MockExecutions.completed("c2"), run_id: null });
  // A snapshot can report executions before it confirms the document.
  store.set(replica.shownDocumentAtom, doc);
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
  expect([...read().keys()]).toEqual([id]);
  expect([...read().get(id)!.executions.values()]).toEqual([
    { record: done, source: "x = 1" },
    { record: rerun, source: "x = 2" },
  ]);
});

it("keeps the newest 50 runs when the stream still reports older executions", () => {
  const { report, read } = setup();
  const records = Array.from({ length: 51 }, (_, i) => ({
    ...MockExecutions.completed(`c${i}`),
    run_id: runId(String(i)),
    created_at: new Date(i * 1000).toISOString(),
  }));
  report(...records);
  const history = read();
  expect([...history.keys()]).toEqual(
    records
      .slice(1)
      .toReversed()
      .map((record) => record.run_id),
  );
  report(records[0]);
  expect(read()).toBe(history);
});

it("corrects a delayed first start without letting slower starts move the clock back", () => {
  const { report, origin } = setup();
  const now = vi.spyOn(performance, "now");
  onTestFinished(() => now.mockRestore());
  const epoch = Date.parse(MockExecutions.T0);

  function start(id: string, startedMs: number, receivedMs: number) {
    const queued = { ...MockExecutions.queued("c1"), run_id: runId(id) };
    report(queued);
    now.mockReturnValue(receivedMs);
    report({
      ...queued,
      state: {
        status: "running",
        started_at: new Date(epoch + startedMs).toISOString(),
      },
    });
  }

  start("first", 0, 2000);
  expect(origin()).toBe(epoch - 2000);
  start("second", 3000, 3000);
  expect(origin()).toBe(epoch);
  start("third", 5000, 6000);
  expect(origin()).toBe(epoch);
});
