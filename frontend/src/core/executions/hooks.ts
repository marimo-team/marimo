/* Copyright 2026 Marimo. All rights reserved. */

import type * as Protocol from "@marimo-team/client/protocol";
import { useAtomValue } from "jotai";
import { autoRunOnChangeAtom } from "@/core/config/config";
import { useDelayElapsed } from "@/hooks/useDelayElapsed";
import { createKeyedAtomHook } from "@/core/state/create-keyed-atom-hook";
import { createKeyedSelectorHook } from "@/core/state/create-keyed-selector-hook";
import {
  cellExecutionAtom,
  cellFreshnessForAtom,
  cellOutlineAtom,
  cellOutputAtom,
  cellOutputInputsAtom,
  scratchOutputAtom,
} from "./atoms";

/**
 * A cell's status, timing, and how it last ended.
 *
 * Host executions describe the run, document analysis identifies blocked
 * cells, and local requests account for runs the host has yet to plan.
 */
export const useCellExecution = createKeyedAtomHook(cellExecutionAtom);

/**
 * Whether a cell's result is current, by the host protocol's rules.
 *
 * The comparison reads the confirmed document, so an edit counts once the
 * host has it, not on the keystroke.
 */
export const useCellFreshness = createKeyedAtomHook(cellFreshnessForAtom);

/** A variable revision can arrive just before the host queues its readers. */
export function useShowChangedInputs(changed: boolean): boolean {
  const autorun = useAtomValue(autoRunOnChangeAtom);
  const delayElapsed = useDelayElapsed(autorun && changed ? 200 : 0);
  return changed && delayElapsed;
}

export function useCellPresentation(id: Protocol.CellId) {
  const execution = useCellExecution(id);
  const actual = useCellFreshness(id);
  const inputsChanged = useShowChangedInputs(
    actual.inputsChanged && execution.status === "idle",
  );
  return {
    execution,
    freshness:
      inputsChanged === actual.inputsChanged
        ? actual
        : { ...actual, inputsChanged },
  };
}

/** What the cell shows: its running value so far, else its result's outcome. */
export const useCellOutput = createKeyedAtomHook(cellOutputAtom);

/**
 * Whether the cell has completed an execution, even one that shows nothing.
 *
 * Tells a cell that ran and has no output from one that has not run yet.
 */
export const useCellHasResult = createKeyedSelectorHook(
  cellOutputInputsAtom,
  (inputs, id: Protocol.CellId) => inputs.results.get(id) != null,
);

/** The headings in the cell's output, for the table of contents. */
export const useCellOutline = createKeyedAtomHook(cellOutlineAtom);

/** What the scratchpad shows, from its latest scratch execution. */
export function useScratchOutput() {
  return useAtomValue(scratchOutputAtom);
}
