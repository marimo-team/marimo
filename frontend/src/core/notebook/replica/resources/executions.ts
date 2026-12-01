/* Copyright 2026 Marimo. All rights reserved. */

import type * as Protocol from "@marimo-team/client/protocol";
import type { HandlerContext, NotebookResource } from "@marimo-team/client";
import {
  type Result,
  type Results,
  retainResult,
  retainScratchResult,
} from "./results";
import { shown, startedAt } from "../execution-state";

/** A console entry or input an execution produced, tagged by kind. */
type ProducedItem =
  | (Protocol.Console & { readonly kind: "console" })
  | (Protocol.Input & { readonly kind: "input" });

/** Time the host published the item, when included in a live event. */
export type Item = ProducedItem & { readonly time?: string };

type ExecutionItem = Protocol.Output | Protocol.Variable | Item;

/** An execution on the stream, with the items it has produced. */
export interface Execution extends Result {
  readonly pendingInputCount: number;
  /** Items by id. `itemsInOrder` sorts them by `seq`. */
  readonly lastSeq?: number;
  /** Fast path for a reader displaying exactly the version before an append. */
  readonly append?: { before: WeakRef<Execution["items"]>; item: Item };
  readonly items: ReadonlyMap<Protocol.ItemId, Item>;
}

/**
 * Runs and executions as the stream reports them.
 *
 * Items and variables leave with their execution. Each cell's last result
 * stays for display while a new execution runs.
 */
export interface Executions {
  readonly runs: ReadonlyMap<Protocol.RunId, Protocol.RunOutput>;
  /** Every execution on the stream, scratch included. */
  readonly executions: ReadonlyMap<Protocol.ExecutionId, Execution>;
  /** The unfinished execution for each cell, or its latest completed one. */
  readonly latest: ReadonlyMap<Protocol.CellId, Protocol.ExecutionId>;
  /** Bindings by defining cell and item id, shared across unrelated stream updates. */
  readonly variables: ReadonlyMap<
    Protocol.CellId,
    ReadonlyMap<Protocol.ItemId, Protocol.Variable>
  >;
  /** Items received during snapshot or replay before their owning execution. */
  readonly pendingItems?: ReadonlyMap<
    Protocol.ExecutionId,
    readonly ExecutionItem[]
  >;
  readonly results: Results;
  readonly scratch: Result | null;
  /** The latest scratch execution to start, including one that printed nothing. */
  readonly scratchConsole?: Execution;
  /** The latest scratch run, if the host could not finish it and says why. */
  readonly scratchFailure?: RunFailure;
}

/** A run the host could not finish, with its reason. */
export interface RunFailure {
  readonly runId: Protocol.RunId;
  readonly message: string;
  readonly completedAt: string;
}

function hostFailure(run: Protocol.RunOutput): RunFailure | undefined {
  const { state } = run;
  return state.status === "completed" &&
    state.outcome.kind === "failed" &&
    state.outcome.message !== null
    ? {
        runId: run.id,
        message: state.outcome.message,
        completedAt: state.completed_at,
      }
    : undefined;
}

type Kind =
  | "cell"
  | "run"
  | "execution"
  | "output"
  | "console"
  | "input"
  | "variable";

/** An execution's items in the order they were produced. */
export function itemsInOrder(execution: Pick<Execution, "items">): Item[] {
  return [...execution.items.values()].toSorted((a, b) => a.seq - b.seq);
}

export function isWaitingForInput(execution: Execution): boolean {
  return (
    execution.record.state.status === "running" &&
    execution.pendingInputCount > 0
  );
}

function isPendingInput(item: Item | undefined): boolean {
  return item?.kind === "input" && item.status === "pending";
}

function without<K, V>(map: ReadonlyMap<K, V>, key: K): ReadonlyMap<K, V> {
  if (!map.has(key)) {
    return map;
  }
  const next = new Map(map);
  next.delete(key);
  return next;
}

function retainScratchConsole(
  state: Executions,
  execution: Execution,
): Execution | undefined {
  const current = state.scratchConsole;
  const { id, cell_id } = execution.record;
  const started_at = startedAt(execution.record);
  if (cell_id !== null || started_at === null) {
    return current;
  }
  if (!current || current.record.id === id) {
    return execution;
  }
  // A late write from an older execution cannot select its console again.
  const previous = state.executions.get(id);
  if (previous && startedAt(previous.record) !== null) {
    return current;
  }
  return Date.parse(started_at) >= Date.parse(startedAt(current.record) ?? "")
    ? execution
    : current;
}

/** Replace an execution without changing which execution its cell is running. */
function set(state: Executions, execution: Execution): Executions {
  const { id } = execution.record;
  return {
    ...state,
    executions: new Map(state.executions).set(id, execution),
    scratchConsole: retainScratchConsole(state, execution),
  };
}

function remove(state: Executions, id: Protocol.ExecutionId): Executions {
  const execution = state.executions.get(id);
  if (execution === undefined) {
    return state.pendingItems?.has(id)
      ? { ...state, pendingItems: without(state.pendingItems, id) }
      : state;
  }
  const cellId = execution.record.cell_id;
  const isLatest = cellId !== null && state.latest.get(cellId) === id;
  const executions = without(state.executions, id);
  let latest = state.latest;
  if (isLatest) {
    const retained = state.results.get(cellId);
    latest =
      retained && executions.has(retained.record.id)
        ? new Map(latest).set(cellId, retained.record.id)
        : without(latest, cellId);
  }
  return {
    ...state,
    executions,
    latest,
    variables: isLatest ? without(state.variables, cellId) : state.variables,
    scratchConsole:
      state.scratchConsole?.record.id === id ? undefined : state.scratchConsole,
  };
}

function withRows(execution: Execution, entries: readonly Item[]): Execution {
  const items = new Map(execution.items);
  let lastSeq = execution.lastSeq ?? -1;
  let pendingInputCount = execution.pendingInputCount;
  let append: Execution["append"];
  for (let item of entries) {
    const original = items.get(item.id);
    pendingInputCount +=
      Number(isPendingInput(item)) - Number(isPendingInput(original));
    if (original) {
      // An input keeps the position and time of its first prompt.
      item = { ...item, time: original.time };
    } else if (entries.length === 1 && item.seq > lastSeq) {
      append = { before: new WeakRef(execution.items), item };
    }
    items.set(item.id, item);
    lastSeq = Math.max(lastSeq, item.seq);
  }
  return { ...execution, append, lastSeq, pendingInputCount, items };
}

function detach(state: Executions, itemId: Protocol.ItemId): Executions {
  for (const execution of state.executions.values()) {
    const item = execution.items.get(itemId);
    if (item) {
      return set(state, {
        ...execution,
        append: undefined,
        pendingInputCount:
          execution.pendingInputCount - Number(isPendingInput(item)),
        items: without(execution.items, itemId),
      });
    }
  }
  return removePendingItem(state, itemId);
}

function bind(
  state: Executions,
  execution: Execution,
  variable: Protocol.Variable,
): Executions {
  const cellId = execution.record.cell_id;
  if (cellId === null) {
    return state;
  }
  const bindings = new Map(state.variables.get(cellId)).set(
    variable.id,
    variable,
  );
  return {
    ...state,
    variables: new Map(state.variables).set(cellId, bindings),
  };
}

function unbind(state: Executions, itemId: Protocol.ItemId): Executions {
  for (const [cellId, bindings] of state.variables) {
    if (bindings.has(itemId)) {
      const variables = new Map(state.variables);
      if (bindings.size === 1) {
        variables.delete(cellId);
      } else {
        variables.set(cellId, without(bindings, itemId));
      }
      return { ...state, variables };
    }
  }
  return removePendingItem(state, itemId);
}

function removePendingItem(
  state: Executions,
  itemId: Protocol.ItemId,
): Executions {
  for (const [id, items] of state.pendingItems ?? []) {
    if (items.some((item) => item.id === itemId)) {
      const remaining = items.filter((item) => item.id !== itemId);
      const pendingItems = new Map(state.pendingItems);
      if (remaining.length === 0) {
        pendingItems.delete(id);
      } else {
        pendingItems.set(id, remaining);
      }
      return { ...state, pendingItems };
    }
  }
  return state;
}

function sameShown(
  a: Pick<Result, "record" | "output">,
  b: Pick<Result, "record" | "output">,
): boolean {
  return JSON.stringify(shown(a)) === JSON.stringify(shown(b));
}

/** Replace an execution and keep its retained copies in step. */
function update(state: Executions, execution: Execution): Executions {
  return {
    ...set(state, execution),
    results: retainResult(state.results, execution),
    scratch: retainScratchResult(state.scratch, execution),
  };
}

function receiveItem(
  state: Executions,
  item: ExecutionItem,
  phase: HandlerContext["phase"],
): Executions {
  const id = item.execution_id;
  const execution = state.executions.get(id);
  if (execution === undefined) {
    if (phase === "live") {
      return state;
    }
    const items = state.pendingItems?.get(id) ?? [];
    return {
      ...state,
      pendingItems: new Map(state.pendingItems).set(id, [...items, item]),
    };
  }
  if ("kind" in item) {
    return set(state, withRows(execution, [item]));
  }
  if ("revision" in item) {
    return bind(state, execution, item);
  }
  const next = { ...execution, output: item };
  return update(state, {
    ...next,
    outputVersion:
      execution.outputVersion + (sameShown(execution, next) ? 0 : 1),
  });
}

/** Carry displayed results and their revisions through a replacement snapshot. */
export function resumeResults(
  next: Executions,
  previous: Executions,
  runtimeId: Protocol.RuntimeId | undefined,
): Executions {
  const resumed = new Map(next.executions);
  for (const [id, execution] of resumed) {
    const retained =
      execution.record.cell_id === null
        ? previous.scratch
        : previous.results.get(execution.record.cell_id);
    const before =
      previous.executions.get(id) ??
      (retained?.record.id === id ? retained : undefined);
    if (before !== undefined) {
      resumed.set(id, {
        ...execution,
        outputVersion:
          before.outputVersion + (sameShown(before, execution) ? 0 : 1),
      });
    }
  }
  const results = new Map(next.results);
  for (const [cellId, result] of results) {
    const execution =
      result === null ? undefined : resumed.get(result.record.id);
    results.set(
      cellId,
      execution === undefined
        ? (previous.results.get(cellId) ?? null)
        : {
            record: execution.record,
            output: execution.output,
            outputVersion: execution.outputVersion,
          },
    );
  }
  const scratch =
    next.scratch === null ? null : resumed.get(next.scratch.record.id);
  return {
    ...next,
    executions: resumed,
    results,
    scratchConsole:
      next.scratchConsole ??
      (previous.scratchConsole?.record.state.status === "completed" &&
      previous.scratchConsole.record.runtime_id === runtimeId
        ? previous.scratchConsole
        : undefined),
    scratch:
      scratch == null
        ? previous.scratch
        : retainScratchResult(previous.scratch, scratch),
  };
}

export const executions: NotebookResource<Executions, Kind> = {
  initial: {
    runs: new Map(),
    executions: new Map(),
    latest: new Map(),
    variables: new Map(),
    results: new Map(),
    scratch: null,
  },
  on: {
    cell: (state, { data: { cell } }, { phase }) => {
      if (state.results.has(cell.id)) {
        return state;
      }
      let results: Results = new Map(state.results).set(cell.id, null);
      if (phase !== "live" && state.latest.has(cell.id)) {
        for (const execution of state.executions.values()) {
          if (execution.record.cell_id === cell.id) {
            results = retainResult(results, execution);
          }
        }
      }
      return { ...state, results };
    },
    "cell.removed": (state, { data }) => ({
      ...state,
      results: without(state.results, data.id),
    }),
    run: (state, { data }) => ({
      ...state,
      runs: new Map(state.runs).set(data.run.id, data.run),
      // A newer scratch run replaces what the last one reported.
      scratchFailure:
        data.run.origin.kind === "code"
          ? hostFailure(data.run)
          : state.scratchFailure,
    }),
    "run.removed": (state, { data }) =>
      state.runs.has(data.id)
        ? { ...state, runs: without(state.runs, data.id) }
        : state,
    execution: (state, { data: { execution: record } }, { phase }) => {
      const previous = state.executions.get(record.id);
      const next = { record, output: previous?.output ?? null };
      const execution: Execution = {
        ...next,
        outputVersion:
          previous === undefined
            ? 0
            : previous.outputVersion + (sameShown(previous, next) ? 0 : 1),
        append: previous?.append,
        pendingInputCount: previous?.pendingInputCount ?? 0,
        lastSeq: previous?.lastSeq,
        items: previous?.items ?? new Map(),
      };
      const items = state.pendingItems?.get(record.id);
      // All buffered console rows and prompts appear in this single update.
      const rows = items?.filter((item) => "kind" in item);
      let updated = update(
        state,
        rows?.length ? withRows(execution, rows) : execution,
      );
      if (items && state.pendingItems) {
        updated = {
          ...updated,
          pendingItems: without(state.pendingItems, record.id),
        };
        for (const item of items) {
          if (!("kind" in item)) {
            updated = receiveItem(updated, item, phase);
          }
        }
      }
      const cellId = record.cell_id;
      if (cellId === null || previous !== undefined) {
        return updated;
      }
      const latest = state.latest.get(cellId);
      // A snapshot can deliver the completed predecessor after its successor.
      if (
        phase === "snapshot" &&
        latest !== undefined &&
        record.state.status === "completed" &&
        state.executions.get(latest)?.record.state.status !== "completed"
      ) {
        return updated;
      }
      return {
        ...updated,
        latest: new Map(state.latest).set(cellId, record.id),
      };
    },
    "execution.removed": (state, { data }) => remove(state, data.id),
    output: (state, { data }, { phase }) =>
      receiveItem(state, data.output, phase),
    console: (state, { data }, { phase }) =>
      receiveItem(
        state,
        { ...data.console, kind: "console", time: data.time },
        phase,
      ),
    "console.removed": (state, { data }) => detach(state, data.id),
    input: (state, { data }, { phase }) =>
      receiveItem(
        state,
        { ...data.input, kind: "input", time: data.time },
        phase,
      ),
    variable: (state, { data }, { phase }) =>
      receiveItem(state, data.variable, phase),
    "variable.removed": (state, { data }) => unbind(state, data.id),
    ready: (state) =>
      state.pendingItems ? { ...state, pendingItems: undefined } : state,
  },
};
