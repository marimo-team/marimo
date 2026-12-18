/* Copyright 2026 Marimo. All rights reserved. */
import type { NotebookState } from "@/core/cells/cells";
import { createCell, seedEditor } from "@/__mocks__/editor";
import { CONFIG } from "@/core/notebook/document/__tests__/fixtures";
import type { EditableCell } from "@/core/notebook/document";

import type * as Protocol from "@marimo-team/client/protocol";
import type { createStore } from "jotai";
import { createRef } from "react";
import { vi } from "vitest";
import type { CellActions } from "@/core/cells/actions";

import { CellId } from "@/core/cells/ids";
import {
  type CellRuntimeState,
  createCellRuntimeState,
} from "@/core/cells/types";
import type { Item } from "@/core/notebook/replica";
import type { MarimoError } from "@/core/kernel/messages";
import { Objects } from "@/utils/objects";
import { MockExecutions } from "./executions";

export const MockNotebook = {
  *cellIds() {
    // Some large number to prevent freezing when this function is misused.
    for (let i = 0; i < 10_000; i++) {
      yield CellId.create();
    }
  },

  notebookState: (opts?: {
    cells: Record<
      CellId,
      Omit<Partial<EditableCell>, "config"> & {
        config?: Partial<EditableCell["config"]>;
      }
    >;
    cellRuntime?: Record<CellId, Partial<CellRuntimeState>>;
  }): NotebookState => {
    const cells = opts?.cells ?? {};
    const cellRuntime = opts?.cellRuntime ?? {};
    const ids = Object.keys(cells) as CellId[];
    return {
      cells: new Map(
        ids.map((id) => [
          id,
          createCell({
            id,
            name: `cell-${id}`,
            ...cells[id],
            config: { ...CONFIG, ...cells[id].config },
          }),
        ]),
      ),
      cellIds: ids,
      cellRuntime: Objects.mapValues(cells, (_data, cid) =>
        createCellRuntimeState({ ...cellRuntime[cid] }),
      ),
      cellHandles: Objects.mapValues(cells, (_data) => createRef()),
      cellLogs: [],
      history: [],
      scrollKey: null,
    };
  },

  cellActions: (actions: Partial<CellActions> = {}): CellActions => {
    // Create a mock that has vi.fn() for all methods
    const mockActions: Record<string, () => void> = {};

    // Create vi.fn() for each action
    for (const [action, fn] of Object.entries(actions)) {
      mockActions[action] = vi.fn().mockImplementation(fn);
    }

    // Merge with provided actions
    return new Proxy(
      {},
      {
        get(_target, prop) {
          if (prop in mockActions) {
            return mockActions[prop as keyof typeof mockActions];
          }
          throw new Error(
            `Action ${String(prop)} not mocked. Please add it to MockNotebook.cellActions({})`,
          );
        },
      },
    ) as unknown as CellActions;
  },

  /**
   * Create properly typed MarimoError objects for testing
   */
  errors: {
    setupRefs: (): MarimoError => ({
      type: "setup-refs",
      edges_with_vars: [],
    }),

    cycle: (): MarimoError => ({
      type: "cycle",
      edges_with_vars: [],
    }),

    multipleDefs: (name: string): MarimoError => ({
      type: "multiple-defs",
      name,
      cells: [],
    }),

    importStar: (msg: string): MarimoError => ({
      type: "import-star",
      msg,
    }),

    exception: (msg: string, exception_type = "RuntimeError"): MarimoError => ({
      type: "exception",
      msg,
      exception_type,
      raising_cell: null,
    }),

    strictException: (msg: string, ref: string): MarimoError => ({
      type: "strict-exception",
      msg,
      ref,
      blamed_cell: null,
    }),

    interruption: (): MarimoError => ({
      type: "interruption",
    }),

    syntax: (msg: string): MarimoError => ({
      type: "syntax",
      msg,
    }),

    unknown: (msg: string): MarimoError => ({
      type: "unknown",
      msg,
      error_type: null,
    }),
  },

  /**
   * Set `store` to a notebook whose cells each ended in a host error.
   *
   * The host reports one error per execution, so each cell gets one.
   */
  withErrors: (
    store: ReturnType<typeof createStore>,
    errors: {
      cellId: CellId;
      cellName: string;
      code?: string;
      error: Partial<Protocol.ErrorOutput>;
      consoleTraceback?: string;
    }[],
  ): NotebookState => {
    const cells: Record<string, Partial<EditableCell>> = {};
    for (const { cellId, cellName, code } of errors) {
      cells[cellId] = {
        name: cellName,
        ...(code === undefined ? {} : { code }),
      };
    }
    const notebookState = MockNotebook.notebookState({ cells });
    seedEditor(store, notebookState);
    const records = errors.map(({ cellId, error, consoleTraceback }) => {
      const record = MockExecutions.failed(cellId, error);
      if (consoleTraceback === undefined) {
        return record;
      }
      const traceback: Item = {
        kind: "console",
        id: `traceback-${record.id}`,
        execution_id: record.id,
        seq: 0,
        content: {
          kind: "media",
          media: {
            mimetype: "application/vnd.marimo+traceback",
            data: consoleTraceback,
          },
        },
      };
      return { ...record, items: [traceback] };
    });
    MockExecutions.seed(store, records);
    return notebookState;
  },
};
