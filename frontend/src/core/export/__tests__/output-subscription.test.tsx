/* Copyright 2026 Marimo. All rights reserved. */

import { act, render } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import { Profiler } from "react";
import { describe, expect, it, onTestFinished, vi } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { MockRequestClient } from "@/__mocks__/requests";
import { cellId } from "@/__tests__/branded";
import { createRenderTracker } from "@/__tests__/render-tracker";
import { pageAppConfigAtom } from "@/core/config/config";
import { cellOutputsAtom, releaseCellOutputAtoms } from "@/core/executions";
import { connectionAtom } from "@/core/network/connection";
import { requestClientAtom } from "@/core/network/requests";
import { ConnectionState } from "@/core/session/types";
import { invariant } from "@/utils/invariant";
import { useAutoExport } from "../hooks";

function AutoExportOwner() {
  useAutoExport();
  return null;
}

describe.each([2, 250])("auto-export with %i cells", (size) => {
  it("does no export work when a plain-text output changes", () => {
    const store = createStore();
    const ids = Array.from({ length: size }, (_, i) => cellId(`cell-${i}`));
    const replica = MockExecutions.seed(
      store,
      ids.map((id) =>
        MockExecutions.shown(id, { mimetype: "text/plain", data: id }),
      ),
    );
    store.set(requestClientAtom, MockRequestClient.create());
    store.set(connectionAtom, { state: ConnectionState.OPEN });
    store.set(pageAppConfigAtom, { auto_download: [] });

    const readOutputs = vi.spyOn(cellOutputsAtom, "read");
    const renders = createRenderTracker();
    const { unmount } = render(
      <Provider store={store}>
        <Profiler id="auto-export" onRender={renders.onRender}>
          <AutoExportOwner />
        </Profiler>
      </Provider>,
    );
    onTestFinished(() => {
      unmount();
      readOutputs.mockRestore();
      ids.forEach(releaseCellOutputAtoms);
    });

    expect(renders.counts()["auto-export"]).toBeGreaterThan(0);
    expect.soft(readOutputs).toHaveBeenCalledTimes(0);
    readOutputs.mockClear();
    renders.reset();

    const [changedCell] = ids;
    act(() => {
      store.set(replica.resultsAtom, (results) => {
        const before = results.get(changedCell);
        invariant(before, "The changed cell has a result");
        return new Map(results).set(changedCell, {
          ...before,
          output: MockExecutions.output(before.record, {
            mimetype: "text/plain",
            data: "updated",
          }),
          outputVersion: before.outputVersion + 1,
        });
      });
    });

    expect({
      aggregateReads: readOutputs.mock.calls.length,
      commits: renders.counts(),
    }).toEqual({ aggregateReads: 0, commits: {} });
  });
});
