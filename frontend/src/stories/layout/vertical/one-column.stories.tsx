/* Copyright 2026 Marimo. All rights reserved. */
import type { NotebookState } from "@/core/cells/cells";
import { seedEditor } from "@/__mocks__/editor";

import type { Meta } from "@storybook/react-vite";
import { createStore, Provider } from "jotai";
import { createRef } from "react";
import { MockExecutions } from "@/__mocks__/executions";
import { cellId } from "@/__tests__/branded";

import { createCellRuntimeState } from "@/core/cells/types";
import { defaultUserConfig, parseAppConfig } from "@/core/config/config-schema";
import { showCodeInRunModeAtom } from "@/core/meta/state";
import { DocumentProvider } from "@/core/notebook/document";
import { connectionAtom } from "@/core/network/connection";
import { requestClientAtom } from "@/core/network/requests";
import { resolveRequestClient } from "@/core/network/resolve";
import { ConnectionState } from "@/core/session/types";
import { CellArray } from "../../../components/editor/renderers/cell-array";
import { CellsRenderer } from "../../../components/editor/renderers/cells-renderer";
import { TooltipProvider } from "../../../components/ui/tooltip";
import type { CellId } from "../../../core/cells/ids";

const LONG_REPR =
  "<dlt.Relation(dataset='jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_jaffle_ingest_dataset_', destination='<dlt.destinations.duckdb(destination_type='duckdb', credentials='local_jaffle.duckdb')>')>";

/** Show the long repr as the cell's result. */
function seedLongRepr(store: ReturnType<typeof createStore>, cellId: CellId) {
  const [record, output] = MockExecutions.shown(cellId, {
    mimetype: "text/plain",
    data: LONG_REPR,
  });
  MockExecutions.seed(store, [
    {
      ...record,
      items: [
        {
          kind: "console",
          id: "printed",
          execution_id: record.id,
          seq: 0,
          content: { kind: "text", stream: "stdout", text: "hello" },
        },
      ],
    },
    output,
  ]);
}

const createLongReprNotebook = (
  cellId: CellId,
  hideCode = false,
): NotebookState => ({
  cells: new Map([
    [
      cellId,
      {
        id: cellId,
        name: "_",
        code: `class LongReprA:
    def __repr__(self):
        return "<dlt.Relation(dataset='" + ("jaffle_ingest_dataset_" * 80) + \\
            "', destination='<dlt.destinations.duckdb(destination_type=\\'duckdb\\'," + \\
            " credentials=\\'local_jaffle.duckdb\\')>')>"

print('hello')
LongReprA()`,
        config: {
          hide_code: hideCode,
          disabled: false,
          expand_output: false,
          column: null,
        },
      },
    ],
  ]),
  cellIds: [cellId],
  cellRuntime: {
    [cellId]: createCellRuntimeState(),
  },
  cellHandles: {
    [cellId]: createRef(),
  },
  cellLogs: [],
  history: [],
  scrollKey: null,
});

export default {
  title: "Layout/Vertical/One Column",
  component: CellsRenderer,
  args: {},
} satisfies Meta<typeof CellsRenderer>;

type W = Window & { __MARIMO_STATIC__?: { files: Record<string, unknown> } };

function LongReprNotebook({
  mode,
  hideCode = false,
}: {
  mode: "edit" | "read";
  hideCode?: boolean;
}) {
  const cid = cellId("Hbol");
  const store = createStore();
  const model = seedEditor(store, createLongReprNotebook(cid, hideCode));
  seedLongRepr(store, cid);
  store.set(connectionAtom, { state: ConnectionState.OPEN });
  store.set(requestClientAtom, resolveRequestClient());
  store.set(showCodeInRunModeAtom, true);
  const appConfig = parseAppConfig({});

  return (
    <Provider store={store}>
      <DocumentProvider model={model}>
        <TooltipProvider>
          <CellsRenderer appConfig={appConfig} mode={mode}>
            {mode === "edit" && (
              <CellArray
                mode={mode}
                userConfig={defaultUserConfig()}
                appConfig={appConfig}
              />
            )}
          </CellsRenderer>
        </TooltipProvider>
      </DocumentProvider>
    </Provider>
  );
}

export const EditModeCodeShownStory = {
  render: () => <LongReprNotebook mode="edit" />,
  name: "Edit Mode - Code Shown",
};
export const EditModeCodeHiddenStory = {
  render: () => <LongReprNotebook mode="edit" hideCode={true} />,
  name: "Edit Mode - Code Hidden",
};
export const ReadModeCodeShownStory = {
  render: () => {
    if (typeof window !== "undefined") {
      (window as W).__MARIMO_STATIC__ = { files: {} };
    }

    return <LongReprNotebook mode="read" />;
  },
  name: "Read Mode - Code Shown",
};
export const ReadModeCodeHiddenStory = {
  render: () => {
    if (typeof window !== "undefined") {
      delete (window as W).__MARIMO_STATIC__;
    }
    return <LongReprNotebook mode="read" />;
  },
  name: "Read Mode - Code Hidden",
};
