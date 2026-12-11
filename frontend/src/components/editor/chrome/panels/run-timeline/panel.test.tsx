/* Copyright 2026 Marimo. All rights reserved. */

import type {
  ExecutionId,
  ExecutionOutput,
  RunId,
  RunOutput,
} from "@marimo-team/client/protocol";
import { MockExecutions, type ExecutionEntries } from "@/__mocks__/executions";
import { MockNotebook } from "@/__mocks__/notebook";
import { cellId, runId } from "@/__tests__/branded";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { atom, createStore, Provider } from "jotai";
import { Profiler } from "react";
import { afterEach, beforeEach, expect, it, onTestFinished, vi } from "vitest";
import { createRenderTracker } from "@/__tests__/render-tracker";
import * as cellLinks from "./trace-cell-link";
import { notebookAtom } from "@/core/cells/cells";
import type { Item } from "@/core/notebook/replica";
import { activeNotebookFrameAtom } from "@/core/session/active-notebook";
import { listedRuns } from "@/components/tracing/run-history";
import {
  activeRunHistoryAtom,
  followRunHistory,
  type RetainedRun,
} from "@/components/tracing/run-history-store";
import RunTimelinePanel from "./panel";

function mockReducedMotion(matches: boolean) {
  vi.stubGlobal("matchMedia", () => ({
    matches,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
}

beforeEach(() => {
  mockReducedMotion(false);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

function hostRun(state: RunOutput["state"], id = runId("run-1")): RunOutput {
  return {
    id,
    notebook_id: "n1",
    runtime_id: "r1",
    created_at: MockExecutions.T0,
    origin: { kind: "runtime" },
    state,
  };
}

/** A retained run, with the host's record of it when `state` is given. */
function retainedRun(
  records: readonly ExecutionOutput[],
  {
    id = runId("run-1"),
    state,
    sources = {},
  }: {
    id?: RunId;
    state?: RunOutput["state"];
    sources?: Record<ExecutionId, string>;
  } = {},
): RetainedRun {
  return {
    id,
    createdAt: records[0].created_at,
    run: state ? hostRun(state, id) : null,
    executions: new Map(
      records.map((record) => [
        record.id,
        { record, source: sources[record.id] },
      ]),
    ),
  };
}

function historyOf(runs: readonly RetainedRun[]) {
  return new Map(runs.map((run) => [run.id, run]));
}

const run = retainedRun([MockExecutions.completed("cell")]);

function renderRunTimeline(
  runs: readonly RetainedRun[] = [run],
  liveRecords: ExecutionEntries = [],
  hostTimeOriginMs: number | null = null,
) {
  const store = createStore();
  const replica = MockExecutions.seed(store, []);
  const { executions } = MockExecutions.inputs(liveRecords);
  const executionsAtom = atom<typeof executions>({
    ...executions,
    runs: new Map(
      runs.flatMap(({ run }) => (run ? [[run.id, run] as const] : [])),
    ),
  });
  const runHistoryAtom = atom(historyOf(runs));
  // Keep the published display snapshot distinct from the command target.
  store.set(activeNotebookFrameAtom, {
    ...replica,
    executionsAtom,
  });
  store.set(activeRunHistoryAtom, {
    historyAtom: runHistoryAtom,
    timeOriginAtom: atom(hostTimeOriginMs),
  });
  render(
    <Provider store={store}>
      <RunTimelinePanel />
    </Provider>,
  );
  function publishHistory(updated: readonly RetainedRun[]) {
    act(() => store.set(runHistoryAtom, historyOf(updated)));
  }

  return { store, executionsAtom, publishHistory };
}

it("keeps focus on an older run when a newer one expands automatically", () => {
  const { publishHistory } = renderRunTimeline();
  const header = screen.getByRole("button", { name: /^Run 1\b/ });
  act(() => header.focus());

  const newer = { ...run, id: runId("run-2") };
  publishHistory([newer, run]);

  expect(header).toHaveFocus();
  expect(header).toHaveAttribute("aria-expanded", "false");
});

it("resolves a trace's cause to its cell or scratch execution and keeps an unresolved id", () => {
  const scratch = MockExecutions.completed(null);
  const first = {
    ...MockExecutions.completed("cell"),
    caused_by_id: scratch.id,
  };
  const second = {
    ...MockExecutions.completed("cell"),
    caused_by_id: first.id,
  };
  const other = {
    ...MockExecutions.completed("other"),
    caused_by_id: "expired",
  };
  renderRunTimeline([retainedRun([scratch, first, second, other])]);
  expect(screen.getByText("Caused by scratch code")).toBeInTheDocument();
  expect(
    screen.getByTitle(`Caused by execution ${first.id}`).querySelector("a"),
  ).toHaveAttribute("href", "#cell-cell");
  expect(screen.getByText("Caused by execution expired")).toBeInTheDocument();
});

it("keeps a dismissed run hidden while the host updates it and clears the rest", () => {
  const other = retainedRun([MockExecutions.completed("other")], {
    id: runId("run-2"),
  });
  const { publishHistory } = renderRunTimeline([run, other]);
  const headers = () => screen.getAllByRole("button", { name: /^Run \d\b/ });
  fireEvent.click(screen.getAllByRole("button", { name: "Dismiss run" })[0]);
  expect(headers()).toHaveLength(1);

  const updated = retainedRun([MockExecutions.completed("cell")]);
  publishHistory([updated, other]);
  expect(headers()).toHaveLength(1);

  fireEvent.click(screen.getByRole("button", { name: "Clear" }));
  expect(screen.getByText("No runs yet")).toBeInTheDocument();
});

it("lists the latest runs in which a cell other than pure markdown executed", () => {
  const markdown = 'mo.md("""hello""")';
  const cell = () => MockExecutions.completed("cell");
  const prose = cell();
  const code = cell();
  const hidden = cell();
  const history = historyOf([
    retainedRun([MockExecutions.completed(null)], { id: runId("scratch") }),
    retainedRun([hidden], {
      id: runId("markdown"),
      sources: { [hidden.id]: markdown },
    }),
    retainedRun([prose, code], {
      id: runId("mixed"),
      sources: { [prose.id]: markdown, [code.id]: "x = 1" },
    }),
    run,
  ]);
  expect(listedRuns(history, new Set()).map((run) => run.id)).toEqual([
    "mixed",
    run.id,
  ]);
  expect(listedRuns(history, new Set([runId("mixed")]))).toEqual([run]);
});

it("links a skipped execution to the cell that caused it", () => {
  const skipped = MockExecutions.execution("publish", {
    status: "completed",
    started_at: null,
    completed_at: MockExecutions.T1,
    depends_on: {},
    outcome: {
      kind: "skipped",
      reason: "upstream-failed",
      message: "An upstream cell failed",
      related: [
        {
          cell_id: cellId("health_check"),
          range: null,
          message: "Raised an exception",
        },
      ],
    },
  });
  renderRunTimeline([retainedRun([skipped])]);
  const row = screen.getByRole("listitem");
  expect(row).toHaveTextContent("Raised an exception in");
  expect(
    within(row).getByRole("link", { name: "Cell health_check" }),
  ).toHaveAttribute("href", "#cell-health_check");
});

it.each([false, true])(
  "stops work while collapsed and catches up on reopen (reduced motion: %s)",
  (reduced) => {
    vi.useFakeTimers({ now: Date.parse(MockExecutions.T0) });
    mockReducedMotion(reduced);
    const running = MockExecutions.running("cell");
    renderRunTimeline(
      [retainedRun([running])],
      [running],
      Date.parse(MockExecutions.T0),
    );
    const header = screen.getByRole("button", { name: /^Run 1\b/ });

    act(() => vi.advanceTimersByTime(250));
    fireEvent.click(header);
    expect(vi.getTimerCount()).toBe(0);

    act(() => vi.advanceTimersByTime(1000));
    fireEvent.click(header);
    expect(screen.getByRole("listitem")).toHaveTextContent("1.25s");
  },
);

it("opens midway through a live run and keeps the host durations after retirement", () => {
  vi.useFakeTimers({ now: 0 });
  const store = createStore();
  const replica = MockExecutions.seed(store, []);
  const lifetime = new AbortController();
  onTestFinished(() => lifetime.abort());
  store.set(
    activeRunHistoryAtom,
    followRunHistory(store, replica, lifetime.signal),
  );

  const queued = MockExecutions.queued("cell");
  const running = { ...queued, state: MockExecutions.running("cell").state };
  const report = (record: ExecutionOutput, state: RunOutput["state"]) => {
    const run = hostRun(state);
    store.set(replica.executionsAtom, {
      ...MockExecutions.inputs([record]).executions,
      runs: new Map([[run.id, run]]),
    });
  };
  report(queued, { status: "queued" });
  vi.advanceTimersByTime(400);
  report(running, { status: "running", started_at: MockExecutions.T0 });
  vi.advanceTimersByTime(1600);
  render(
    <Provider store={store}>
      <RunTimelinePanel />
    </Provider>,
  );

  const header = screen.getByRole("button", { name: /^Run 1\b/ });
  const row = screen.getByRole("listitem");
  expect(header).toHaveTextContent("1.60s elapsed");
  expect(row).toHaveTextContent("1.60s");

  vi.setSystemTime(-30_000);
  act(() => vi.advanceTimersByTime(500));
  expect(header).toHaveTextContent("2.10s elapsed");
  const completed = { ...MockExecutions.took("cell", 2100), id: queued.id };
  act(() => {
    report(completed, {
      status: "completed",
      started_at: MockExecutions.T0,
      completed_at: new Date(
        Date.parse(MockExecutions.T0) + 2150,
      ).toISOString(),
      outcome: { kind: "failed", message: "Runtime disconnected" },
    });
    store.set(replica.executionsAtom, MockExecutions.inputs([]).executions);
    vi.advanceTimersByTime(1000);
  });
  expect(header).toHaveTextContent("Failed");
  expect(header).toHaveTextContent("2.15s elapsed");
  expect(row).toHaveTextContent("2.10s");
});

it("shows running status without a timer until tracing has an anchor", () => {
  vi.useFakeTimers();
  const running = MockExecutions.running("cell");
  const retained = retainedRun([running], {
    state: { status: "running", started_at: MockExecutions.T0 },
  });
  renderRunTimeline([retained], [running]);
  const header = screen.getByRole("button", { name: /^Run 1\b/ });
  const row = screen.getByRole("listitem");
  expect(header).toHaveTextContent("Running");
  expect(header).not.toHaveTextContent("elapsed");
  expect(within(row).getByText("Running")).toBeVisible();
  expect(row.querySelector(".trace-elapsed")).toBeNull();
  expect(vi.getTimerCount()).toBe(0);
});

it("shows cancellation without an elapsed time when the cell never started", () => {
  const id = runId("cda901fc-2005-4b62-951a-030a4d601f0a");
  const state = {
    status: "completed",
    started_at: null,
    completed_at: MockExecutions.T1,
    outcome: { kind: "cancelled" },
  } as const;

  const cell = MockExecutions.execution("cell", { ...state, depends_on: {} });
  renderRunTimeline([retainedRun([cell], { id, state })]);

  const header = screen.getByRole("button", { name: /^Run cda901fc\b/ });
  const row = screen.getByRole("listitem");

  expect(header.title).toContain(id);
  expect(header).toHaveTextContent("Cancelled");
  expect(header).not.toHaveTextContent("elapsed");
  expect(row).toHaveTextContent("Cancelled");
  expect(row).not.toHaveTextContent(/\d+(?:\.\d+)?(?:ms|s)\b/);
});

it("orders executions started within the same millisecond, with pending cells last", () => {
  const later = MockExecutions.execution("sample", {
    status: "running",
    started_at: "2026-10-01T10:00:00.123900Z",
  });
  const early = MockExecutions.execution("sample", {
    status: "completed",
    started_at: "2026-10-01T12:00:00.123100+02:00",
    completed_at: "2026-10-01T10:00:00.123800Z",
    depends_on: {},
    outcome: { kind: "succeeded" },
  });
  const queued = MockExecutions.queued("pending");
  const { store } = renderRunTimeline([
    retainedRun([queued, later, early], {
      sources: { [early.id]: "x = 1\nprint(x)", [later.id]: "x = 2" },
    }),
  ]);
  act(() =>
    store.set(
      notebookAtom,
      MockNotebook.notebookState({
        cellData: {
          [cellId("sample")]: { name: "Sample" },
          [cellId("pending")]: { name: "_" },
        },
      }),
    ),
  );
  const [first, second, last] = screen.getAllByRole("listitem");
  expect(
    within(first).getByRole("link", { name: "cell-0 Sample" }),
  ).toHaveTextContent("cell-0 Sample");
  expect(within(last).getByRole("link", { name: "cell-1" })).toHaveTextContent(
    "cell-1",
  );
  expect(within(first).getByText("x = 1")).toBeVisible();
  expect(within(second).getByText("x = 2")).toBeVisible();
  expect(last).toHaveTextContent("Queued");
});

it.each([1, 100])(
  "keeps timing a cell waiting for input without rerendering its %i finished siblings",
  (count) => {
    vi.useFakeTimers({ now: Date.parse(MockExecutions.T1) + 100 });
    const previous = MockExecutions.completed("prompt");
    const siblings = Array.from({ length: count - 1 }, (_, i) =>
      MockExecutions.completed(`finished-${i}`),
    );
    const renders = createRenderTracker();
    const TraceCellLink = cellLinks.TraceCellLink;
    vi.spyOn(cellLinks, "TraceCellLink").mockImplementation((props) => (
      <Profiler id={props.cellId} onRender={renders.onRender}>
        <TraceCellLink {...props} />
      </Profiler>
    ));
    const current = MockExecutions.execution("prompt", {
      status: "running",
      started_at: MockExecutions.T1,
    });
    const prompt: Item = {
      kind: "input",
      id: "prompt-1",
      execution_id: current.id,
      seq: 0,
      prompt: "Name?",
      password: false,
      status: "pending",
    };
    const { store, executionsAtom } = renderRunTimeline(
      [retainedRun([...siblings, previous, current])],
      [{ ...current, items: [prompt] }],
      Date.parse(MockExecutions.T1) + 100,
    );
    const row = screen.getByTitle(`Execution ${current.id}`);
    expect(within(row).getByText("Waiting for input")).toBeVisible();
    expect(row).toHaveTextContent("100ms");
    expect(screen.getByTitle(`Execution ${previous.id}`)).toHaveTextContent(
      "Succeeded",
    );

    renders.reset();
    act(() => vi.advanceTimersByTime(320));
    act(() => vi.advanceTimersToNextFrame());
    const elapsed = `${Date.now() - Date.parse(MockExecutions.T1)}ms`;
    expect(row).toHaveTextContent(elapsed);
    expect(Object.keys(renders.counts())).toEqual(["prompt"]);

    renders.reset();
    act(() =>
      store.set(
        executionsAtom,
        MockExecutions.inputs([
          { ...current, items: [{ ...prompt, status: "answered" }] },
        ]).executions,
      ),
    );
    expect(within(row).getByText("Running")).toBeVisible();
    expect(row).toHaveTextContent(elapsed);
    expect(renders.counts()).toEqual({ prompt: 1 });
  },
);
