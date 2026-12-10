/* Copyright 2026 Marimo. All rights reserved. */
// @vitest-environment jsdom

import type { NotebookTransport } from "@marimo-team/client";
import { atom, createStore, type Getter } from "jotai/vanilla";
import { expect, it, onTestFinished, vi } from "vitest";
import { mockAnimationFrames } from "@/__mocks__/animation-frames";
import { configurationRecord } from "@/__mocks__/configuration";
import { MockExecutions } from "@/__mocks__/executions";
import { cellId, runId } from "@/__tests__/branded";
import {
  cellExecutionAtom,
  cellOutputAtom,
  cellFreshnessForAtom,
  releaseCellOutputAtoms,
} from "@/core/executions/atoms";
import {
  activeNotebookFrameAtom,
  activeNotebookReplicaAtom,
} from "@/core/session/active-notebook";
import { createReplicaFrame } from "../frame";
import { createNotebookReplica } from "../replica";
import { fakeBackend, fixtureMessages } from "./fixtures";

async function setup() {
  const advanceFrame = mockAnimationFrames();
  const store = createStore();
  const replica = createNotebookReplica(store);
  const lifetime = new AbortController();
  onTestFinished(() => lifetime.abort());
  const frame = createReplicaFrame(store, replica, { signal: lifetime.signal });
  store.set(activeNotebookReplicaAtom, replica);
  store.set(activeNotebookFrameAtom, frame);
  let receive!: Parameters<NotebookTransport>[1]["message"];
  const onNotification = vi.fn();
  const onExecution = vi.fn();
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
      { onNotification, onExecution },
    ),
  );
  await vi.waitFor(() => expect(receive).toBeDefined());
  fixtureMessages("notebook-events.sse").forEach(receive);
  advanceFrame();
  return {
    store,
    replica,
    frame,
    lifetime,
    receive,
    advanceFrame,
    onNotification,
    onExecution,
  };
}

it("updates commands and observers immediately, publishing a coherent display once per frame", async () => {
  const {
    store,
    replica,
    frame,
    receive,
    advanceFrame,
    onNotification,
    onExecution,
  } = await setup();
  const view = atom((get) => [
    get(frame.executionsAtom),
    get(frame.resultsAtom),
    get(frame.shownDocumentAtom),
  ]);
  const changed = vi.fn();
  onTestFinished(store.sub(view, changed));
  const before = store.get(view);
  onNotification.mockClear();
  onExecution.mockClear();
  fixtureMessages("run-cells.sse").forEach(receive);
  receive({ event: "marimo", data: { marimo: { op: "reload" } } });
  expect(onExecution).toHaveBeenCalled();
  expect(onNotification).toHaveBeenCalledWith({ op: "reload" });
  expect(store.get(replica.executionsAtom)).not.toBe(before[0]);
  expect(store.get(view)).toBe(before);
  expect(changed).not.toHaveBeenCalled();
  advanceFrame();
  expect(changed).toHaveBeenCalledOnce();
  expect(store.get(view)).toEqual([
    store.get(replica.executionsAtom),
    store.get(replica.resultsAtom),
    store.get(replica.shownDocumentAtom),
  ]);
  advanceFrame();
  expect(changed).toHaveBeenCalledOnce();
});

it("keeps a published run's executions stable across later frames", async () => {
  const { store, frame, receive, advanceFrame } = await setup();
  const [run, first, second, ...updates] = fixtureMessages("run-cells.sse");
  receive(run);
  receive(first);
  advanceFrame();

  const published = store.get(frame.runHistoryAtom);
  const id = runId("run-cells");
  const members = published.get(id)!.executions;
  receive(second);
  updates.forEach(receive);
  expect(store.get(frame.runHistoryAtom)).toBe(published);
  advanceFrame();

  const latest = store.get(frame.runHistoryAtom).get(id)!;
  expect([...members.keys()]).toEqual(["e12"]);
  expect(members.get("e12")?.record.state.status).toBe("queued");
  expect([...latest.executions.keys()]).toEqual(["e12", "e13"]);
  expect(latest.executions.get("e12")?.record.state.status).toBe("completed");
});

it.each([false, true])(
  "retains an intermediate matching analysis (previous analysis: %s)",
  async (hasPrevious) => {
    const { store, replica, frame, receive, advanceFrame } = await setup();
    const document = store.get(replica.documentAtom)!;
    const base = {
      notebook_id: document.revision.notebook_id,
      document_etag: document.revision.etag,
      cells: {},
    };
    if (hasPrevious) {
      receive({ event: "analysis", data: { analysis: base } });
      advanceFrame();
    }
    const changed = vi.fn();
    onTestFinished(store.sub(frame.analysisAtom, changed));
    const analysis = {
      ...base,
      cells: { c1: { defs: ["x"], refs: [], parents: [], diagnostics: [] } },
    };
    receive({ event: "analysis", data: { analysis } });
    receive({
      event: "document",
      data: {
        document: {
          ...document.revision,
          etag: "next",
          version: document.revision.version + 1,
        },
      },
    });
    const expected = { freshness: "stale", analysis, document };
    expect(store.get(replica.analysisAtom)).toEqual(expected);
    expect(changed).not.toHaveBeenCalled();
    advanceFrame();
    expect(store.get(frame.analysisAtom)).toEqual(expected);
    expect(changed).toHaveBeenCalledOnce();
  },
);

it("unsubscribes and cancels publication on abort, while the replica keeps receiving", async () => {
  const { store, replica, frame, lifetime, receive, advanceFrame } =
    await setup();
  const before = store.get(frame.executionsAtom);
  const changed = vi.fn();
  onTestFinished(store.sub(frame.executionsAtom, changed));
  fixtureMessages("run-cells.sse").forEach(receive);
  lifetime.abort();
  advanceFrame();
  expect(store.get(frame.executionsAtom)).toBe(before);
  expect(store.get(replica.executionsAtom)).not.toBe(before);
  expect(changed).not.toHaveBeenCalled();
  const subscribe = vi.spyOn(store, "sub");
  const stopped = createReplicaFrame(store, replica, {
    signal: lifetime.signal,
  });
  expect(subscribe).not.toHaveBeenCalled();
  expect(store.get(stopped.executionsAtom)).toBe(
    store.get(replica.executionsAtom),
  );
});

it.each([5, 500])(
  "shares the frame's subscriptions across %s cell views and does no display work between frames",
  (count) => {
    const advanceFrame = mockAnimationFrames();
    const store = createStore();
    const replica = MockExecutions.seed(store, []);
    const lifetime = new AbortController();
    onTestFinished(() => lifetime.abort());
    const subscribe = vi.spyOn(store, "sub");
    const frame = createReplicaFrame(store, replica, {
      signal: lifetime.signal,
    });
    // One for the display atoms and one for the run history.
    expect(subscribe).toHaveBeenCalledTimes(2);
    store.set(activeNotebookFrameAtom, frame);
    const changed = vi.fn();
    for (let i = 0; i < count; i++) {
      const id = cellId(`c${i}`);
      for (const view of [
        cellExecutionAtom(id),
        cellOutputAtom(id),
        cellFreshnessForAtom(id),
      ]) {
        onTestFinished(store.sub(view, changed));
      }
      onTestFinished(() => releaseCellOutputAtoms(id));
    }
    const read = vi.fn((get: Getter) => get(frame.executionsAtom));
    const display = atom(read);
    onTestFinished(store.sub(display, () => undefined));
    read.mockClear();
    for (let i = 0; i < 1000; i++) {
      store.set(
        replica.executionsAtom,
        MockExecutions.inputs([MockExecutions.running("c0")]).executions,
      );
    }
    expect(read).not.toHaveBeenCalled();
    expect(changed).not.toHaveBeenCalled();
    advanceFrame();
    expect(read).toHaveBeenCalledOnce();
    expect(changed).toHaveBeenCalledOnce();
  },
);

it("publishes configuration with the display frame while commands can read it immediately", async () => {
  const { store, replica, frame, receive, advanceFrame } = await setup();
  const record = configurationRecord();
  record.effective_config.display = { theme: "dark" };
  const before = store.get(frame.configurationAtom);
  receive({
    event: "marimo.configuration",
    id: "100",
    data: { "marimo.configuration": record },
  });
  expect(store.get(replica.configurationAtom)).toEqual(record);
  expect(store.get(frame.configurationAtom)).toBe(before);
  advanceFrame();
  expect(store.get(frame.configurationAtom)).toEqual(record);
});
