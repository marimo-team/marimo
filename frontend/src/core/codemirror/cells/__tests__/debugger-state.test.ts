/* Copyright 2026 Marimo. All rights reserved. */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { NotebookClient } from "@marimo-team/client";
import { MockExecutions } from "@/__mocks__/executions";
import { fakeBackend } from "@/core/notebook/replica/__tests__/fixtures";
import { cellId } from "@/__tests__/branded";
import { store } from "@/core/state/jotai";
import {
  activeLineAtom,
  breakpointsAtom,
  clearCellBreakpoints,
  createActiveLineInfoAtom,
  createCellBreakpointsAtom,
  createDebuggerLineAtom,
  setActiveLine,
  toggleBreakpoint,
} from "../debugger-state";

const replace = vi.fn<NotebookClient["extensions"]["breakpoints"]["replace"]>();

const cell1 = cellId("cell1");
const cell2 = cellId("cell2");

describe("debugger-state", () => {
  let replica: ReturnType<typeof MockExecutions.seed>;
  beforeEach(() => {
    replica = MockExecutions.seed(store, []);
    store.set(replica.breakpointsAtom, { runtime_id: "r1", cells: {} });
    store.set(replica.notebookAtom, {
      ...MockExecutions.notebook(),
      operations: ["notebook.extensions.breakpoints.replace"],
    });
    const backend = fakeBackend();
    store.set(replica.backendAtom, {
      ...backend,
      notebook: (id) => ({
        ...backend.notebook(id),
        extensions: { breakpoints: { replace } },
      }),
    });
    replace.mockImplementation(async ({ body }) => {
      const data = { runtime_id: "r1", cells: body.cells };
      store.set(replica.breakpointsAtom, data);
      return { ok: true, status: 200, data };
    });
    store.set(activeLineAtom, null);
    vi.clearAllMocks();
  });

  describe("toggleBreakpoint", () => {
    it("adds a breakpoint and syncs the full set to the kernel", async () => {
      toggleBreakpoint(cell1, 3);

      expect(store.get(breakpointsAtom).get(cell1)).toEqual(new Set([3]));
      await vi.waitFor(() =>
        expect(replace).toHaveBeenCalledWith({
          body: { cells: { [cell1]: [3] } },
        }),
      );
    });

    it("removes a breakpoint on second toggle and drops the cell once empty", async () => {
      toggleBreakpoint(cell1, 3);
      toggleBreakpoint(cell1, 3);

      expect(store.get(breakpointsAtom).has(cell1)).toBe(false);
      await vi.waitFor(() =>
        expect(replace).toHaveBeenLastCalledWith({ body: { cells: {} } }),
      );
    });

    it("sends lines sorted ascending for a cell with multiple breakpoints", async () => {
      toggleBreakpoint(cell1, 5);
      toggleBreakpoint(cell1, 2);

      await vi.waitFor(() =>
        expect(replace).toHaveBeenLastCalledWith({
          body: { cells: { [cell1]: [2, 5] } },
        }),
      );
    });

    it("sends rapid edits in order even if the first stream record is skipped", async () => {
      const first =
        Promise.withResolvers<Awaited<ReturnType<typeof replace>>>();
      replace.mockReturnValueOnce(first.promise);
      toggleBreakpoint(cell1, 1);
      await vi.waitFor(() => expect(replace).toHaveBeenCalledTimes(1));
      toggleBreakpoint(cell2, 2);
      expect(store.get(breakpointsAtom).get(cell2)).toEqual(new Set([2]));
      expect(replace).toHaveBeenCalledTimes(1);
      first.resolve({
        ok: true,
        status: 200,
        data: { runtime_id: "r1", cells: { [cell1]: [1] } },
      });
      await vi.waitFor(() =>
        expect(replace).toHaveBeenLastCalledWith({
          body: { cells: { [cell1]: [1], [cell2]: [2] } },
        }),
      );
    });

    it("keeps an accepted edit visible until the next streamed set", async () => {
      replace.mockResolvedValueOnce({
        ok: true,
        status: 200,
        data: { runtime_id: "r1", cells: { [cell1]: [3] } },
      });
      toggleBreakpoint(cell1, 3);
      await vi.waitFor(() => expect(replace).toHaveBeenCalledTimes(1));
      expect(store.get(breakpointsAtom).get(cell1)).toEqual(new Set([3]));
      store.set(replica.breakpointsAtom, {
        runtime_id: "r1",
        cells: { [cell2]: [4] },
      });
      expect(store.get(breakpointsAtom)).toEqual(
        new Map([[cell2, new Set([4])]]),
      );
    });

    it("leaves the gutter unchanged when the notebook does not advertise writes", () => {
      store.set(replica.notebookAtom, {
        ...MockExecutions.notebook(),
        operations: [],
      });
      toggleBreakpoint(cell1, 3);
      expect(store.get(breakpointsAtom).size).toBe(0);
      expect(replace).not.toHaveBeenCalled();
    });

    it("restores the streamed set if the host refuses a replacement", async () => {
      replace.mockResolvedValueOnce({
        ok: false,
        status: 409,
        problem: {
          type: "urn:marimo:problem:no-runtime",
          title: "No runtime",
          status: 409,
        },
      });
      toggleBreakpoint(cell1, 3);
      expect(store.get(breakpointsAtom).has(cell1)).toBe(true);
      await vi.waitFor(() =>
        expect(store.get(breakpointsAtom).has(cell1)).toBe(false),
      );
    });

    it("keeps breakpoints for other cells independent", () => {
      toggleBreakpoint(cell1, 1);
      toggleBreakpoint(cell2, 2);

      expect(store.get(breakpointsAtom).get(cell1)).toEqual(new Set([1]));
      expect(store.get(breakpointsAtom).get(cell2)).toEqual(new Set([2]));
    });
  });

  describe("clearCellBreakpoints", () => {
    it("removes all breakpoints for a cell and syncs", async () => {
      toggleBreakpoint(cell1, 1);
      toggleBreakpoint(cell1, 2);
      vi.clearAllMocks();

      clearCellBreakpoints(cell1);

      expect(store.get(breakpointsAtom).has(cell1)).toBe(false);
      await vi.waitFor(() =>
        expect(replace).toHaveBeenCalledWith({ body: { cells: {} } }),
      );
    });

    it("is a no-op when the cell has no breakpoints", () => {
      clearCellBreakpoints(cell1);

      expect(replace).not.toHaveBeenCalled();
    });
  });

  describe("createCellBreakpointsAtom", () => {
    it("returns the empty set for a cell with no breakpoints", () => {
      const atom = createCellBreakpointsAtom(cell1);
      expect(store.get(atom)).toEqual(new Set());
    });

    it("reflects breakpoints for its own cell only", () => {
      toggleBreakpoint(cell1, 7);
      const cell1Atom = createCellBreakpointsAtom(cell1);
      const cell2Atom = createCellBreakpointsAtom(cell2);

      expect(store.get(cell1Atom)).toEqual(new Set([7]));
      expect(store.get(cell2Atom)).toEqual(new Set());
    });
  });

  describe("createDebuggerLineAtom", () => {
    it("returns null when no line is set", () => {
      const atom = createDebuggerLineAtom(cell1);
      expect(store.get(atom)).toBeNull();
    });

    it("returns the line only for the matching cell", () => {
      store.set(activeLineAtom, { cellId: cell1, line: 10, startedAtMs: 0 });

      expect(store.get(createDebuggerLineAtom(cell1))).toBe(10);
      expect(store.get(createDebuggerLineAtom(cell2))).toBeNull();
    });
  });

  describe("setActiveLine", () => {
    beforeEach(() => {
      vi.useFakeTimers();
    });

    afterEach(() => {
      vi.useRealTimers();
    });

    it("stamps startedAtMs when the line is first set", () => {
      vi.setSystemTime(1000);
      setActiveLine({ cellId: cell1, line: 3 });

      expect(store.get(activeLineAtom)).toEqual({
        cellId: cell1,
        line: 3,
        startedAtMs: 1000,
      });
    });

    it("preserves startedAtMs when the same line is set again", () => {
      vi.setSystemTime(1000);
      setActiveLine({ cellId: cell1, line: 3 });
      vi.setSystemTime(2000);
      setActiveLine({ cellId: cell1, line: 3 });

      expect(store.get(activeLineAtom)).toEqual({
        cellId: cell1,
        line: 3,
        startedAtMs: 1000,
      });
    });

    it("resets startedAtMs when the line changes", () => {
      vi.setSystemTime(1000);
      setActiveLine({ cellId: cell1, line: 3 });
      vi.setSystemTime(2000);
      setActiveLine({ cellId: cell1, line: 4 });

      expect(store.get(activeLineAtom)).toEqual({
        cellId: cell1,
        line: 4,
        startedAtMs: 2000,
      });
    });

    it("resets startedAtMs when the cell changes", () => {
      vi.setSystemTime(1000);
      setActiveLine({ cellId: cell1, line: 3 });
      vi.setSystemTime(2000);
      setActiveLine({ cellId: cell2, line: 3 });

      expect(store.get(activeLineAtom)).toEqual({
        cellId: cell2,
        line: 3,
        startedAtMs: 2000,
      });
    });

    it("clears the active line on null", () => {
      setActiveLine({ cellId: cell1, line: 3 });
      setActiveLine(null);

      expect(store.get(activeLineAtom)).toBeNull();
    });
  });

  describe("createActiveLineInfoAtom", () => {
    it("returns null when no line is set", () => {
      expect(store.get(createActiveLineInfoAtom(cell1))).toBeNull();
    });

    it("returns line info only for the matching cell", () => {
      store.set(activeLineAtom, { cellId: cell1, line: 10, startedAtMs: 42 });

      expect(store.get(createActiveLineInfoAtom(cell1))).toEqual({
        line: 10,
        startedAtMs: 42,
      });
      expect(store.get(createActiveLineInfoAtom(cell2))).toBeNull();
    });
  });
});
