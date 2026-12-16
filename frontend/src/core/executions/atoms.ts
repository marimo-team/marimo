/* Copyright 2026 Marimo. All rights reserved. */

/** The active notebook's executions and runtime as the editor reads them. */

import type * as Protocol from "@marimo-team/client/protocol";
import { dequal } from "dequal";
import { atom, type Atom, type createStore, type Getter } from "jotai";
import { atomFamily, selectAtom } from "jotai/utils";
import type { CellId } from "@/core/cells/ids";
import { parseOutline } from "@/core/dom/outline";
import {
  ConnectionState,
  type Executions,
  type NotebookReplica,
  type FrameSource,
  type Result,
  type Results,
} from "@/core/notebook/replica";
import { EMBEDDED } from "@/core/cells/session";
import { atomWithSelectedInputs } from "@/core/state/atom-with-selected-inputs";
import {
  activeNotebookReplicaAtom,
  activeNotebookFrameAtom,
  awaitingRuntimeAtom,
} from "@/core/session/active-notebook";
import { Functions } from "@/utils/functions";
import { type CellFreshnessInputs, freshnessOf } from "./freshness";
import {
  type CellOutputInputs,
  type ClearedOutput,
  cellOutputsView,
  resultOutput,
  shownCellExecution,
  shownExecution,
  scratchOutputView,
} from "./output";
import {
  anyRunning,
  blockedDescendants,
  type CellExecutionInputs,
  queuedOrRunningCount,
  executionView,
  awaitingRun,
} from "./select";
import { shown } from "@/core/notebook/replica";

type Store = ReturnType<typeof createStore>;

const NO_EXECUTIONS: Executions = {
  variables: new Map(),
  runs: new Map(),
  executions: new Map(),
  latest: new Map(),
  results: new Map(),
  scratch: null,
};
const NO_RESULTS: Results = new Map();
const NO_CELLS: ReadonlyMap<Protocol.CellId, Protocol.CellOutput> = new Map();
const NO_REQUESTS: ReadonlySet<RunRequest> = new Set();
const NO_REQUESTED: ReadonlySet<Protocol.CellId> = new Set();
const NO_BLOCKED: ReadonlySet<Protocol.CellId> = new Set();
const NO_CLEARED: ReadonlyMap<Protocol.CellId, ClearedOutput> = new Map();

/** The notebook a replica is showing, which the editor's marks belong to. */
interface ShownNotebook {
  readonly replica: NotebookReplica;
  readonly id: Protocol.NotebookId;
  readonly generation: number;
}

type Marks<T> = {
  readonly notebook: ShownNotebook;
  readonly value: T;
} | null;

/**
 * A run this browser has asked the host for.
 *
 * The host answers some time after the request is made, and by then the
 * notebook may have been replaced or the same cells asked for again. So
 * the functions that handle the answer are given the request back, and
 * they act only on it, in the notebook it was made in.
 */
export interface RunRequest {
  readonly notebook: ShownNotebook;
  readonly cells: readonly Protocol.CellId[];
}

/**
 * Requests whose run has not appeared on the stream yet.
 *
 * They let a requested cell read as queued right away. Once the host
 * accepts the run, the stream shows it with the same cells named on it,
 * and the request is no longer needed. A request the host refuses, or
 * that the browser gives up on, is withdrawn instead.
 */
const requestsAtom = atom<Marks<ReadonlySet<RunRequest>>>(null);

function sameNotebook(
  marked: ShownNotebook,
  shown: ShownNotebook | null,
): boolean {
  return (
    shown !== null &&
    marked.replica === shown.replica &&
    marked.id === shown.id &&
    marked.generation === shown.generation
  );
}

function current<T>(marks: Marks<T>, shown: ShownNotebook | null, empty: T): T {
  return marks !== null && sameNotebook(marks.notebook, shown)
    ? marks.value
    : empty;
}

type ReplicaSource = Atom<FrameSource | null>;

function createShownNotebookAtom(source: ReplicaSource) {
  return atom((get): ShownNotebook | null => {
    const replica = get(activeNotebookReplicaAtom);
    const state = get(source);
    if (replica === null || state === null) {
      return null;
    }
    const notebook = get(state.notebookAtom);
    return notebook === null
      ? null
      : { replica, id: notebook.id, generation: get(state.generationAtom) };
  });
}

const shownNotebookAtom = createShownNotebookAtom(activeNotebookReplicaAtom);

/** Whether the request still belongs to the current stream. */
export function isCurrent(store: Store, request: RunRequest): boolean {
  return sameNotebook(request.notebook, store.get(shownNotebookAtom));
}

function createExecutionInputsAtom(source: ReplicaSource) {
  const notebookAtom = createShownNotebookAtom(source);
  const requestedCellsAtom = atom((get) => {
    const requests = current(get(requestsAtom), get(notebookAtom), NO_REQUESTS);
    return requests.size === 0
      ? NO_REQUESTED
      : new Set([...requests].flatMap((request) => request.cells));
  });
  const blockedCellsAtom = atom((get) => {
    const replica = get(source);
    const view = replica && get(replica.analysisAtom);
    const shownBlocked = view
      ? blockedDescendants(view.analysis, view.document.cells.values())
      : NO_BLOCKED;
    return {
      shownBlocked,
      blocked: view?.freshness === "current" ? shownBlocked : NO_BLOCKED,
    };
  });
  return atom((get): CellExecutionInputs => {
    const replica = get(source);
    const document = replica === null ? null : get(replica.shownDocumentAtom);
    return {
      executions:
        replica === null ? NO_EXECUTIONS : get(replica.executionsAtom),
      results: replica === null ? NO_RESULTS : get(replica.resultsAtom),
      cells: document?.cells ?? NO_CELLS,
      requested: get(requestedCellsAtom),
      ...get(blockedCellsAtom),
      runtimeId:
        replica === null ? null : (get(replica.runtimeAtom)?.id ?? null),
    };
  });
}

/** Current received state for commands and runtime gates. */
export const cellExecutionInputsAtom = createExecutionInputsAtom(
  activeNotebookReplicaAtom,
);
/** Display state for cell views. */
export const frameCellExecutionInputsAtom = createExecutionInputsAtom(
  activeNotebookFrameAtom,
);

function createFreshnessAtom(source: ReplicaSource) {
  const inputsAtom = selectAtom(
    atom((get): CellFreshnessInputs => {
      const replica = get(source);
      const document = replica === null ? null : get(replica.shownDocumentAtom);
      // Snapshot results may arrive before their document.
      if (replica === null || document === null) {
        return {
          cells: NO_CELLS,
          executions: NO_EXECUTIONS,
          results: NO_RESULTS,
        };
      }
      return {
        cells: document.cells,
        executions: get(replica.executionsAtom),
        results: get(replica.resultsAtom),
      };
    }),
    (inputs) => inputs,
    (a, b) =>
      a.cells === b.cells &&
      a.executions.variables === b.executions.variables &&
      a.executions.latest === b.executions.latest &&
      sameRecords(a.executions.executions, b.executions.executions) &&
      sameRecords(a.results, b.results),
  );
  return atom((get) => freshnessOf(get(inputsAtom)));
}

function sameRecords<
  K,
  V extends { readonly record: Protocol.ExecutionOutput } | null,
>(a: ReadonlyMap<K, V>, b: ReadonlyMap<K, V>): boolean {
  if (a === b) {
    return true;
  }
  if (a.size !== b.size) {
    return false;
  }
  for (const [id, value] of a) {
    if (!b.has(id) || value?.record !== b.get(id)?.record) {
      return false;
    }
  }
  return true;
}

/** Freshness by cell id, indexed once per change to its inputs. */
export const cellFreshnessAtom = createFreshnessAtom(activeNotebookReplicaAtom);
export const frameCellFreshnessAtom = createFreshnessAtom(
  activeNotebookFrameAtom,
);

/** What each cell showed when this browser cleared it. */
const clearedOutputsAtom =
  atom<Marks<ReadonlyMap<Protocol.CellId, ClearedOutput>>>(null);

const displayedNotebookAtom = atom((get): ShownNotebook | null => {
  const replica = get(activeNotebookReplicaAtom);
  const frame = get(activeNotebookFrameAtom);
  const document = frame === null ? null : get(frame.shownDocumentAtom);
  return replica === null || frame === null || document === null
    ? null
    : {
        replica,
        id: document.revision.notebook_id,
        generation: get(frame.generationAtom),
      };
});

function createOutputInputsAtom(
  source: ReplicaSource,
  notebookAtom: Atom<ShownNotebook | null>,
) {
  return atom((get): CellOutputInputs => {
    const state = get(source);
    return {
      executions: state === null ? NO_EXECUTIONS : get(state.executionsAtom),
      results: state === null ? NO_RESULTS : get(state.resultsAtom),
      cleared: current(get(clearedOutputsAtom), get(notebookAtom), NO_CLEARED),
      cells:
        state === null
          ? NO_CELLS
          : (get(state.documentAtom)?.cells ?? NO_CELLS),
    };
  });
}

/** What each cell shows in the last published frame. */
export const cellOutputInputsAtom = createOutputInputsAtom(
  activeNotebookFrameAtom,
  displayedNotebookAtom,
);

const immediateOutputInputsAtom = createOutputInputsAtom(
  activeNotebookReplicaAtom,
  shownNotebookAtom,
);

/** Read at export time, including output received since the last display frame. */
export const cellOutputsAtom = atom((get) =>
  cellOutputsView(get(immediateOutputInputsAtom)),
);

function latestFor(executions: Executions, id: Protocol.CellId) {
  const latest = executions.latest.get(id);
  return latest === undefined ? undefined : executions.executions.get(latest);
}

export const cellExecutionAtom = atomFamily((id: Protocol.CellId) => {
  const view = atomWithSelectedInputs(
    frameCellExecutionInputsAtom,
    (inputs) =>
      [
        latestFor(inputs.executions, id)?.record,
        inputs.results.get(id)?.record,
        inputs.cells.get(id),
        inputs.requested.has(id),
        inputs.blocked.has(id),
        inputs.shownBlocked.has(id),
        inputs.runtimeId,
        inputs.executions.runs,
      ] as const,
    ([
      record,
      result,
      cell,
      requested,
      blocked,
      shownBlocked,
      runtimeId,
      runs,
    ]) => {
      return executionView({
        latest: record ?? null,
        result: result ?? null,
        blocked,
        shownBlocked,
        runtimeId,
        queued:
          cell !== undefined &&
          !cell.config.disabled &&
          !blocked &&
          (requested ||
            awaitingRun(runs, id, record?.run_id ?? result?.run_id)),
      });
    },
  );
  return selectAtom(view, (execution) => execution, dequal);
});

/** One cell's output, derived only when its display inputs change. */
export const cellOutputAtom = atomFamily((id: CellId) => {
  const view = atomWithSelectedInputs(
    cellOutputInputsAtom,
    (inputs) => {
      const latest = latestFor(inputs.executions, id);
      return [
        latest?.record,
        latest?.output,
        latest?.outputVersion,
        inputs.results.get(id),
        inputs.cleared.get(id),
        inputs.cells.get(id),
      ] as const;
    },
    ([record, output, outputVersion, result, cleared, cell]) => {
      const showing = shownCellExecution(
        record
          ? {
              record,
              output: output ?? null,
              outputVersion: outputVersion ?? 0,
            }
          : undefined,
        result ?? null,
      );
      return resultOutput(showing, cell, cleared);
    },
  );
  return selectAtom(view, (output) => output, dequal);
});

/** Shared by scratchpad consumers; cell output and console updates leave it alone. */
export const scratchOutputAtom = selectAtom(
  atomWithSelectedInputs(
    cellOutputInputsAtom,
    ({ executions }) => [executions.scratch, executions.scratchFailure],
    ([scratch, scratchFailure]) =>
      scratchOutputView({ scratch, scratchFailure }),
  ),
  (output) => output,
  dequal,
);

export const cellFreshnessForAtom = atomFamily((id: Protocol.CellId) =>
  selectAtom(
    frameCellFreshnessAtom,
    (freshness) => freshness(id),
    (a, b) =>
      a.sourceChanged === b.sourceChanged &&
      a.inputsChanged === b.inputsChanged,
  ),
);

/** The headings in a cell's output, for the table of contents and folding. */
export const cellOutlineAtom = atomFamily((cellId: CellId) => {
  const outline = atomWithSelectedInputs(
    cellOutputAtom(cellId),
    (output) => [output?.mimetype, output?.data],
    ([mimetype, data]) =>
      mimetype == null || data == null
        ? null
        : parseOutline({ mimetype, data }),
  );
  return selectAtom(outline, Functions.identity, dequal);
});

/**
 * Whether no runtime produced `showing`: it was restored from the session
 * file stored beside the notebook, or the page was served with it.
 */
function isRestored(showing: Result | null): boolean {
  const runtimeId = showing?.record.runtime_id;
  return runtimeId === null || runtimeId === EMBEDDED;
}

/**
 * Whether a cell shows a restored output, so the notebook's code did not
 * produce what is on screen. Turns false once a run of the cell shows
 * something.
 */
export const cellShowsRestoredOutputAtom = atomFamily((cellId: CellId) =>
  atom((get) => isRestored(shownExecution(get(cellOutputInputsAtom), cellId))),
);

/** Whether any cell shows a restored output. */
export const anyCellShowsRestoredOutputAtom = atom((get) => {
  const inputs = get(cellOutputInputsAtom);
  for (const ids of [inputs.results.keys(), inputs.executions.latest.keys()]) {
    for (const id of ids) {
      if (isRestored(shownExecution(inputs, id))) {
        return true;
      }
    }
  }
  return false;
});

/** Drop the cached atoms of a cell that left the document. */
export function releaseCellOutputAtoms(cellId: CellId): void {
  cellOutputAtom.remove(cellId);
  cellShowsRestoredOutputAtom.remove(cellId);
  cellExecutionAtom.remove(cellId);
  cellFreshnessForAtom.remove(cellId);
  cellOutlineAtom.remove(cellId);
}

/** Hide what `cellIds` show now, until each shows something new. */
export function clearCellOutputs(
  store: Pick<Store, "get" | "set">,
  cellIds: readonly Protocol.CellId[],
): void {
  const inputs = store.get(cellOutputInputsAtom);
  const next = new Map(inputs.cleared);
  for (const cellId of cellIds) {
    const showing = shownExecution(inputs, cellId);
    if (showing != null && shown(showing) !== null) {
      next.set(cellId, {
        execution: showing.record.id,
        version: showing.outputVersion,
      });
    }
  }
  const notebook = store.get(displayedNotebookAtom);
  store.set(
    clearedOutputsAtom,
    notebook === null ? null : { notebook, value: next },
  );
}

/** The runtime's status, null while the notebook has none or the stream is not ready. */
export const runtimeStatusAtom = atom((get) => {
  const replica = get(activeNotebookReplicaAtom);
  return replica === null
    ? null
    : (get(replica.runtimeAtom)?.state.status ?? null);
});

export const notebookIsRunningAtom = atom((get) =>
  anyRunning(get(cellExecutionInputsAtom).executions),
);

export const notebookQueuedOrRunningCountAtom = atom((get) =>
  queuedOrRunningCount(get(cellExecutionInputsAtom)),
);

type RuntimeRequirement = "attached" | "ready";
type RuntimeReadiness = "ready" | "waiting" | { refused: string };

/** Whether the original notebook can accept an edit or a run. */
function runtimeReadiness(
  get: Getter,
  notebook: ShownNotebook | null,
  until: RuntimeRequirement,
): RuntimeReadiness {
  const replica = get(activeNotebookReplicaAtom);
  if (replica === null) {
    return { refused: "No notebook is connected" };
  }
  const shown = get(shownNotebookAtom);
  const backend = get(replica.backendAtom);
  if (
    backend === null ||
    get(replica.connectionAtom).state === ConnectionState.CLOSED ||
    (notebook !== null && !sameNotebook(notebook, shown))
  ) {
    return { refused: "The notebook is disconnected" };
  }
  // A run requested during reconnect still needs its first snapshot.
  if (shown === null || get(awaitingRuntimeAtom)) {
    return "waiting";
  }
  // Editing needs the session, even when its kernel has stopped.
  if (until === "attached") {
    return "ready";
  }
  const runtime = get(replica.runtimeAtom);
  if (runtime === null) {
    return { refused: "The notebook has no runtime" };
  }
  switch (runtime.state.status) {
    case "ready":
      return "ready";
    case "ended": {
      const { outcome } = runtime.state;
      return {
        refused:
          outcome.kind === "failed"
            ? (outcome.message ?? "The runtime failed")
            : "The notebook has no runtime",
      };
    }
    default:
      return "waiting";
  }
}

/** Wait for the runtime, rejecting if the stream ends or changes. */
export function waitForRuntime(
  store: Store,
  until: RuntimeRequirement,
  signal?: AbortSignal,
): Promise<void> {
  const notebook = store.get(shownNotebookAtom);
  if (
    !signal?.aborted &&
    runtimeReadiness(store.get, notebook, until) === "ready"
  ) {
    return Promise.resolve();
  }
  const runtimeReadinessAtom = atom((get) =>
    runtimeReadiness(get, notebook, until),
  );
  return new Promise((resolve, reject) => {
    const unsubscribe = store.sub(runtimeReadinessAtom, check);
    signal?.addEventListener("abort", check);
    function check() {
      const readiness = store.get(runtimeReadinessAtom);
      if (signal?.aborted) {
        reject(signal.reason);
      } else if (readiness === "waiting") {
        return;
      } else if (readiness === "ready") {
        resolve();
      } else {
        reject(new Error(readiness.refused));
      }
      unsubscribe();
      signal?.removeEventListener("abort", check);
    }
    check();
  });
}

/**
 * Record that this browser is asking the host to run `cellIds`, so that
 * they read as queued before the host has answered.
 *
 * A disabled cell, or one with a disabled ancestor, may be among them
 * so the kernel can set it aside, but the views do not show it as queued.
 * Returns null while no notebook is shown, since there is nothing to
 * record the request against.
 */
export function requestRun(
  store: Store,
  cellIds: readonly Protocol.CellId[],
): RunRequest | null {
  const notebook = store.get(shownNotebookAtom);
  if (notebook === null) {
    return null;
  }
  const request: RunRequest = { notebook, cells: [...cellIds] };
  const kept = current(store.get(requestsAtom), notebook, NO_REQUESTS);
  store.set(requestsAtom, { notebook, value: new Set(kept).add(request) });
  return request;
}

/** Forget a request the host refused or the browser gave up on. */
export function withdrawRequest(store: Store, request: RunRequest): void {
  const marks = store.get(requestsAtom);
  if (marks === null || !marks.value.has(request)) {
    return;
  }
  const value = new Set(marks.value);
  value.delete(request);
  store.set(requestsAtom, { notebook: marks.notebook, value });
}

/**
 * Keep a request until the run the host accepted for it appears on the
 * stream, which can happen after the response has arrived. From then on
 * the run itself says which cells are queued. If the notebook is no
 * longer shown by then, the request is simply dropped.
 */
export function acceptRun(
  store: Store,
  request: RunRequest,
  run: Protocol.RunOutput,
): void {
  const waitingAtom = atom(
    (get) =>
      sameNotebook(request.notebook, get(shownNotebookAtom)) &&
      !get(request.notebook.replica.executionsAtom).runs.has(run.id),
  );
  const unsubscribe = store.sub(waitingAtom, check);
  function check() {
    if (store.get(waitingAtom)) {
      return;
    }
    unsubscribe();
    withdrawRequest(store, request);
  }
  check();
}
