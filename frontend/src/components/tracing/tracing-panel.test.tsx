/* Copyright 2026 Marimo. All rights reserved. */

import { MockExecutions } from "@/__mocks__/executions";
import { runId } from "@/__tests__/branded";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { atom, createStore, Provider } from "jotai";
import { describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { ExecutionOutput } from "@marimo-team/client/protocol";
import { activeRunHistoryAtom, type RetainedRun } from "./run-history-store";
import { listedRuns, MAX_RUNS } from "./run-history";
import { Tracing } from "./tracing";

vi.mock("react-vega", () => ({ useVegaEmbed: () => undefined }));
vi.mock("vega-lite", () => ({ compile: () => ({ spec: {} }) }));
vi.mock("@/components/editor/chrome/panels/panel-context", () => ({
  usePanelSection: () => "sidebar",
}));

function retained(
  id: string,
  records: readonly ExecutionOutput[],
  source?: string,
): RetainedRun {
  return {
    id: runId(id),
    createdAt: records[0].created_at,
    run: null,
    executions: new Map(
      records.map((record) => [
        record.id,
        { record: { ...record, run_id: runId(id) }, source },
      ]),
    ),
  };
}

function historyOf(...runs: RetainedRun[]) {
  return new Map(runs.map((run) => [run.id, run]));
}

const run = retained("run-1", [MockExecutions.completed("cell")], "print(1)");

function renderTracing(runs: RetainedRun[] = [run]) {
  const store = createStore();
  MockExecutions.seed(store, []);
  const runHistoryAtom = atom(historyOf(...runs));
  store.set(activeRunHistoryAtom, runHistoryAtom);
  render(
    <Provider store={store}>
      <TooltipProvider>
        <Tracing />
      </TooltipProvider>
    </Provider>,
  );
  return { store, runHistoryAtom };
}

describe("trace disclosure keyboard focus", () => {
  it.each([false, true])(
    "keeps the header focused across toggles (inline=%s)",
    (inline) => {
      renderTracing();
      if (inline) {
        fireEvent.click(screen.getByRole("checkbox", { name: "Inline chart" }));
      }
      const header = screen.getByRole("button", { name: /^Run -/ });
      act(() => header.focus());
      for (const expanded of [false, true, false]) {
        // Native buttons emit a click with detail=0 for keyboard activation.
        fireEvent.click(header, { detail: 0 });
        expect(screen.getByRole("button", { name: /^Run -/ })).toBe(header);
        expect(header).toHaveFocus();
        expect(header).toHaveAttribute("aria-expanded", String(expanded));
      }
    },
  );

  it("does not steal focus when a newer run expands automatically", () => {
    const { store, runHistoryAtom } = renderTracing();
    const header = screen.getByRole("button", { name: /^Run -/ });
    act(() => header.focus());
    const newer = retained("run-2", [
      { ...MockExecutions.completed("cell"), created_at: MockExecutions.T1 },
    ]);
    act(() => store.set(runHistoryAtom, historyOf(newer, run)));
    expect(screen.getAllByRole("button", { name: /^Run -/ })[1]).toBe(header);
    expect(header).toHaveFocus();
    expect(header).toHaveAttribute("aria-expanded", "false");
  });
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
  renderTracing([retained("run-1", [scratch, first, second, other])]);
  expect(screen.getByText("Caused by scratch code")).toBeInTheDocument();
  expect(
    screen.getByTitle(`Caused by execution ${first.id}`).querySelector("a"),
  ).toHaveAttribute("href", "#cell-cell");
  expect(screen.getByText("Caused by execution expired")).toBeInTheDocument();
});

it("keeps a dismissed run hidden while the host updates it and clears the rest", () => {
  const other = retained("run-2", [MockExecutions.completed("other")]);
  const { store, runHistoryAtom } = renderTracing([run, other]);
  fireEvent.click(screen.getAllByRole("button", { name: "Dismiss run" })[0]);
  expect(screen.getAllByRole("button", { name: /^Run -/ })).toHaveLength(1);
  const updated = retained("run-1", [MockExecutions.completed("cell")]);
  act(() => store.set(runHistoryAtom, historyOf(updated, other)));
  expect(screen.getAllByRole("button", { name: /^Run -/ })).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "Clear" }));
  expect(screen.getByText("No traces")).toBeInTheDocument();
});

it("lists the latest runs in which a cell other than pure markdown executed", () => {
  const markdown = 'mo.md("""hello""")';
  const cell = () => MockExecutions.completed("cell");
  const runs = Array.from({ length: MAX_RUNS + 1 }, (_, i) =>
    retained(`run-${i}`, [cell()]),
  );
  const mixed = retained("mixed", [cell()], markdown);
  const code = { record: cell(), source: "x = 1" };
  const history = historyOf(
    retained("scratch", [MockExecutions.completed(null)]),
    retained("markdown", [cell()], markdown),
    {
      ...mixed,
      executions: new Map([...mixed.executions, [code.record.id, code]]),
    },
    ...runs,
  );
  expect(listedRuns(history, new Set()).map((run) => run.id)).toEqual([
    "mixed",
    ...runs.slice(0, MAX_RUNS - 1).map((run) => run.id),
  ]);
  expect(
    listedRuns(history, new Set([runId("mixed")]), 1).map((run) => run.id),
  ).toEqual(["run-0"]);
});
