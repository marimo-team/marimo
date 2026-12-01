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
import { assert, beforeEach, expect, it, onTestFinished, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { createRenderTracker } from "@/__tests__/render-tracker";
import * as cellLinks from "./trace-cell-link";
import { notebookAtom } from "@/core/cells/cells";
import type { Item, RetainedRun } from "@/core/notebook/replica";
import { activeNotebookFrameAtom } from "@/core/session/active-notebook";
import { listedRuns, MAX_RUNS } from "./run-history";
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
  onTestFinished(() => {
    vi.unstubAllGlobals();
  });
});

/** A retained run, with the host's record of it when `state` is given. */
function withExecutions(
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
    run: state
      ? {
          id,
          notebook_id: "n1",
          runtime_id: "r1",
          created_at: MockExecutions.T0,
          origin: { kind: "runtime" },
          state,
        }
      : null,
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

const run = withExecutions([MockExecutions.completed("cell")]);

function renderTracing(
  runs: readonly RetainedRun[] = [run],
  liveRecords: ExecutionEntries = [],
) {
  const store = createStore();
  const replica = MockExecutions.seed(store, []);
  const { executions } = MockExecutions.inputs(liveRecords);
  const executionsAtom = atom(executions);
  const runHistoryAtom = atom(historyOf(runs));
  // Keep the published display snapshot distinct from the command target.
  store.set(activeNotebookFrameAtom, {
    ...replica,
    hostTimeOriginAtom: atom(Date.now() - performance.now()),
    executionsAtom,
    runHistoryAtom,
  });
  render(
    <Provider store={store}>
      <TooltipProvider>
        <RunTimelinePanel />
      </TooltipProvider>
    </Provider>,
  );
  function publishHistory(updated: readonly RetainedRun[]) {
    act(() => store.set(runHistoryAtom, historyOf(updated)));
  }

  return { store, executionsAtom, publishHistory };
}

it("keeps focus on an older run when a newer one expands automatically", () => {
  const { publishHistory } = renderTracing();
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
  renderTracing([withExecutions([scratch, first, second, other])]);
  expect(screen.getByText("Caused by scratch code")).toBeInTheDocument();
  expect(
    screen.getByTitle(`Caused by execution ${first.id}`).querySelector("a"),
  ).toHaveAttribute("href", "#cell-cell");
  expect(screen.getByText("Caused by execution expired")).toBeInTheDocument();
});

it("keeps a dismissed run hidden while the host updates it and clears the rest", () => {
  const other = withExecutions([MockExecutions.completed("other")], {
    id: runId("run-2"),
  });
  const { publishHistory } = renderTracing([run, other]);
  const headers = () => screen.getAllByRole("button", { name: /^Run \d\b/ });
  fireEvent.click(screen.getAllByRole("button", { name: "Dismiss run" })[0]);
  expect(headers()).toHaveLength(1);

  const updated = withExecutions([MockExecutions.completed("cell")]);
  publishHistory([updated, other]);
  expect(headers()).toHaveLength(1);

  fireEvent.click(screen.getByRole("button", { name: "Clear" }));
  expect(screen.getByText("No traces")).toBeInTheDocument();
});

it("lists the latest runs in which a cell other than pure markdown executed", () => {
  const markdown = 'mo.md("""hello""")';
  const cell = () => MockExecutions.completed("cell");
  const runs = Array.from({ length: MAX_RUNS + 1 }, (_, i) =>
    withExecutions([cell()], { id: runId(`run-${i}`) }),
  );
  const prose = cell();
  const code = cell();
  const hidden = cell();
  const history = historyOf([
    withExecutions([MockExecutions.completed(null)], { id: runId("scratch") }),
    withExecutions([hidden], {
      id: runId("markdown"),
      sources: { [hidden.id]: markdown },
    }),
    withExecutions([prose, code], {
      id: runId("mixed"),
      sources: { [prose.id]: markdown, [code.id]: "x = 1" },
    }),
    ...runs,
  ]);
  expect(listedRuns(history, new Set()).map((run) => run.id)).toEqual([
    "mixed",
    ...runs.slice(0, MAX_RUNS - 1).map((run) => run.id),
  ]);
  expect(listedRuns(history, new Set([runId("mixed")]))[0].id).toBe("run-0");
});

function startClock(now: number) {
  vi.useFakeTimers({ now });
  onTestFinished(() => {
    vi.useRealTimers();
  });
}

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
  renderTracing([withExecutions([skipped])]);
  const row = screen.getByRole("listitem");
  expect(row).toHaveTextContent("Raised an exception in");
  expect(
    within(row).getByRole("link", { name: "Cell health_check" }),
  ).toHaveAttribute("href", "#cell-health_check");
});

it.each([false, true])(
  "stops work while collapsed and catches up on reopen (reduced motion: %s)",
  (reduced) => {
    startClock(Date.parse(MockExecutions.T0));
    mockReducedMotion(reduced);
    const running = MockExecutions.running("cell");
    renderTracing([withExecutions([running])], [running]);
    const header = screen.getByRole("button", { name: /^Run 1\b/ });

    act(() => vi.advanceTimersByTime(250));
    fireEvent.click(header);
    expect(vi.getTimerCount()).toBe(0);

    act(() => vi.advanceTimersByTime(1000));
    fireEvent.click(header);
    expect(screen.getByRole("listitem")).toHaveTextContent("1.25s");
  },
);

it("uses the host clock while running and the host outcome and timestamps after completion", () => {
  const start = Date.parse(MockExecutions.T0);
  startClock(start + 1600);
  const first = MockExecutions.took("first", 500);
  const last = MockExecutions.queued("last");
  const running = withExecutions([first, last], {
    state: { status: "running", started_at: MockExecutions.T0 },
  });
  const { store, executionsAtom, publishHistory } = renderTracing(
    [running],
    [first, last],
  );

  // The browser wall clock jumps backwards while the host keeps running.
  vi.setSystemTime(start - 30_000);
  const hostRun = running.run;
  assert(hostRun);
  act(() =>
    store.set(executionsAtom, (before) => ({
      ...before,
      runs: new Map([[hostRun.id, hostRun]]),
    })),
  );
  const header = screen.getByRole("button", { name: /^Run 1\b/ });
  expect(header).toHaveTextContent("1 of 2 finished");

  fireEvent.click(header);
  act(() => vi.advanceTimersByTime(500));
  expect(header).toHaveTextContent("2.10s elapsed");

  const completed = withExecutions(
    [first, { ...MockExecutions.took("last", 100), id: last.id }],
    {
      state: {
        status: "completed",
        started_at: MockExecutions.T0,
        completed_at: new Date(start + 2150).toISOString(),
        outcome: { kind: "failed", message: "Runtime disconnected" },
      },
    },
  );
  publishHistory([completed]);
  act(() => vi.advanceTimersByTime(1000));
  expect(header).toHaveTextContent("Failed");
  expect(header).toHaveTextContent("2.15s elapsed");

  fireEvent.click(header);
  expect(screen.getByTitle(`Execution ${last.id}`)).toHaveTextContent("100ms");
});

function renderCancelledRun(startedAt: string | null) {
  const id = runId("cda901fc-2005-4b62-951a-030a4d601f0a");
  const state = {
    status: "completed",
    started_at: startedAt,
    completed_at: MockExecutions.T1,
    outcome: { kind: "cancelled" },
  } as const;

  const cell = MockExecutions.execution("cell", { ...state, depends_on: {} });
  renderTracing([withExecutions([cell], { id, state })]);

  const header = screen.getByRole("button", { name: /^Run cda901fc\b/ });
  const row = screen.getByRole("listitem");
  return { id, header, row };
}

it("shows cancellation without an elapsed time when the cell never started", () => {
  const { id, header, row } = renderCancelledRun(null);

  expect(header.title).toContain(id);
  expect(header).toHaveTextContent("Cancelled");
  expect(header).not.toHaveTextContent("elapsed");
  expect(row).toHaveTextContent("Cancelled");
  expect(row).not.toHaveTextContent(/\d+(?:\.\d+)?(?:ms|s)\b/);
});

it("keeps the elapsed time when a running cell is cancelled", () => {
  const { header, row } = renderCancelledRun(MockExecutions.T0);

  expect(header).toHaveTextContent("1.50s elapsed");
  expect(row).toHaveTextContent("Cancelled");
  expect(row).toHaveTextContent("1.50s");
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
  const { store } = renderTracing([
    withExecutions([queued, later, early], {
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
    startClock(Date.parse(MockExecutions.T1) + 100);
    const previous = MockExecutions.completed("prompt");
    const siblings = Array.from({ length: count - 1 }, (_, i) =>
      MockExecutions.completed(`finished-${i}`),
    );
    const renders = createRenderTracker();
    const TraceCellLink = cellLinks.TraceCellLink;
    const spy = vi
      .spyOn(cellLinks, "TraceCellLink")
      .mockImplementation((props) => (
        <Profiler id={props.cellId} onRender={renders.onRender}>
          <TraceCellLink {...props} />
        </Profiler>
      ));
    onTestFinished(() => spy.mockRestore());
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
    const { store, executionsAtom } = renderTracing(
      [withExecutions([...siblings, previous, current])],
      [{ ...current, items: [prompt] }],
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
