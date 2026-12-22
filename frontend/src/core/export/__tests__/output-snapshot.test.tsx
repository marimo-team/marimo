/* Copyright 2026 Marimo. All rights reserved. */

import { act, fireEvent, renderHook, waitFor } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import type { ComponentType, ReactNode } from "react";
import { describe, expect, it, onTestFinished, vi } from "vitest";
import { mockAnimationFrames } from "@/__mocks__/animation-frames";
import { MockModules } from "@/__mocks__/common";
import { configurationRecord } from "@/__mocks__/configuration";
import { defaultUserConfig } from "@/core/config/config-schema";
import { MockExecutions } from "@/__mocks__/executions";
import { MockRequestClient } from "@/__mocks__/requests";
import { cellId } from "@/__tests__/branded";
import {
  DEFAULT_EXPORT_OPTIONS,
  exportOptionsAtom,
} from "@/components/editor/actions/export-dialog/state";
import { useExportDialog } from "@/components/editor/actions/export-dialog/use-export-dialog";
import { OutputRenderer } from "@/components/editor/Output";
import { CellOutputId } from "@/core/cells/ids";
import { releaseCellOutputAtoms, useCellOutput } from "@/core/executions";
import { connectionAtom } from "@/core/network/connection";
import { requestClientAtom } from "@/core/network/requests";
import { document as notebookDocument } from "@/core/notebook/document/__tests__/fixtures";
import { createReplicaFrame } from "@/core/notebook/replica";
import { executions } from "@/core/notebook/replica/resources/executions";
import { filenameAtom } from "@/core/saving/file-state";
import { activeNotebookFrameAtom } from "@/core/session/active-notebook";
import { ConnectionState } from "@/core/session/types";
import { Deferred } from "@/utils/Deferred";
import { ProgressState } from "@/utils/progress";
import { toPng } from "@/utils/html-to-image";
import { captureTracker, useAutoExport, useEnrichCellOutputs } from "../hooks";

interface ChartProps {
  onEmbed: () => void;
  "data-marimo-vega-ready"?: boolean;
}
const chartModule = new Deferred<{ default: ComponentType<ChartProps> }>();
vi.mock("@/components/charts/lazy", async () => {
  const { lazy } = await import("react");
  return { LazyVegaEmbed: lazy(() => chartModule.promise) };
});

vi.mock(
  "@/components/ui/use-toast",
  () => MockModules.toastWithControls().mock,
);

vi.mock("@/utils/html-to-image", () => ({
  toPng: vi.fn(),
}));

vi.mock("@/utils/download", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/utils/download")>()),
  downloadExportedFile: vi.fn(),
}));

const CELL_ID = cellId("c1");
const OUTPUT_ID = CellOutputId.create(CELL_ID);
const OLD_OUTPUT = "previous output";
const NEW_OUTPUT = "latest output";

function png(text: string) {
  return `data:image/png;base64,${btoa(text)}`;
}

function Output() {
  const output = useCellOutput(CELL_ID);
  return (
    <div id={OUTPUT_ID}>
      {output && <OutputRenderer cellId={CELL_ID} message={output} />}
    </div>
  );
}

interface ExportTrigger {
  isAvailable: boolean;
  start: () => void;
}

function useManualExport(): ExportTrigger {
  const dialog = useExportDialog({ initialFormat: "ipynb", onClose: vi.fn() });
  return {
    isAvailable: dialog.selected.status.available,
    start: dialog.submit,
  };
}

function useAutomaticExport(): ExportTrigger {
  useAutoExport();
  return {
    isAvailable: true,
    start: () => fireEvent(document, new Event("visibilitychange")),
  };
}

describe("IPYNB output snapshots", () => {
  it("retries the same chart after its module and view finish loading", async () => {
    const store = createStore();
    const chart = vi.fn((props: ChartProps) => (
      <div data-marimo-vega-ready={props["data-marimo-vega-ready"]}>
        rendered chart
      </div>
    ));
    captureTracker.reset();
    onTestFinished(() => {
      releaseCellOutputAtoms(CELL_ID);
      captureTracker.reset();
    });
    const showChart = (mark: string) =>
      MockExecutions.seed(store, [
        MockExecutions.shown(CELL_ID, {
          mimetype: "application/vnd.vegalite.v5+json",
          data: JSON.stringify({ mark }),
        }),
      ]);
    showChart("point");
    vi.mocked(toPng)
      .mockClear()
      .mockImplementation(async (node) => png(node.textContent ?? ""));
    const { result } = renderHook(useEnrichCellOutputs, {
      wrapper: ({ children }: { children: ReactNode }) => (
        <Provider store={store}>
          <Output />
          {children}
        </Provider>
      ),
    });
    const capture = () =>
      result.current({ progress: ProgressState.indeterminate() });
    expect(document.getElementById(OUTPUT_ID)).toHaveTextContent(
      "Loading chart",
    );
    expect(await capture()).toEqual({});
    await act(async () => chartModule.resolve({ default: chart }));
    expect(await capture()).toEqual({});
    expect(toPng).not.toHaveBeenCalled();
    act(() => chart.mock.lastCall![0].onEmbed());
    expect(await capture()).toEqual({
      [CELL_ID]: ["image/png", png("rendered chart")],
    });
    expect(await capture()).toEqual({});
    expect(toPng).toHaveBeenCalledOnce();

    act(() => {
      showChart("bar");
    });
    expect(await capture()).toEqual({});
    expect(toPng).toHaveBeenCalledOnce();
  });

  it.each([
    { mode: "manual", useExport: useManualExport, request: "exportAsIPYNB" },
    {
      mode: "automatic",
      useExport: useAutomaticExport,
      request: "autoExportAsIPYNB",
    },
  ] as const)(
    "uploads the latest browser output before $mode export while a display frame is pending",
    async ({ useExport, request }) => {
      captureTracker.reset();
      const advanceFrame = mockAnimationFrames();
      const lifetime = new AbortController();
      onTestFinished(() => {
        lifetime.abort();
        releaseCellOutputAtoms(CELL_ID);
        captureTracker.reset();
      });
      const store = createStore();
      const notebook = notebookDocument();
      const running = MockExecutions.running(CELL_ID);
      const previous = MockExecutions.output(running, {
        mimetype: "text/plain",
        data: OLD_OUTPUT,
      });
      const replica = MockExecutions.seed(
        store,
        [running, previous],
        null,
        notebook,
      );
      const config = defaultUserConfig();
      config.runtime.auto_download = ["ipynb"];
      store.set(replica.configurationAtom, configurationRecord(config));
      store.set(
        activeNotebookFrameAtom,
        createReplicaFrame(store, replica, { signal: lifetime.signal }),
      );
      store.set(connectionAtom, { state: ConnectionState.OPEN });
      store.set(filenameAtom, "notebook.py");
      store.set(exportOptionsAtom, {
        ...DEFAULT_EXPORT_OPTIONS,
        ipynb: { ...DEFAULT_EXPORT_OPTIONS.ipynb, includeOutputs: true },
      });
      const requests = MockRequestClient.create();
      store.set(requestClientAtom, requests);
      const uploaded = new Deferred<null>();
      requests.updateCellOutputs.mockReturnValueOnce(uploaded.promise);
      vi.mocked(toPng).mockImplementation(async (node) =>
        png(node.textContent ?? ""),
      );

      const { result } = renderHook(useExport, {
        wrapper: ({ children }: { children: ReactNode }) => (
          <Provider store={store}>
            <Output />
            {children}
          </Provider>
        ),
      });
      await waitFor(() => expect(result.current.isAvailable).toBe(true));

      const output = MockExecutions.output(running, {
        mimetype: "text/html",
        data: `<strong>${NEW_OUTPUT}</strong>`,
      });
      act(() => {
        store.set(replica.executionsAtom, (state) =>
          executions.on.output!(
            state,
            { event: "output", id: "2", data: { output } },
            { phase: "live" },
          ),
        );
      });
      expect(document.getElementById(OUTPUT_ID)).toHaveTextContent(OLD_OUTPUT);

      await act(async () => {
        result.current.start();
      });
      expect(requests.updateCellOutputs).toHaveBeenCalledExactlyOnceWith({
        cellIdsToOutput: { [CELL_ID]: ["image/png", png(NEW_OUTPUT)] },
      });
      expect(requests[request]).not.toHaveBeenCalled();

      await act(async () => uploaded.resolve(null));
      expect(requests[request]).toHaveBeenCalledOnce();
      act(advanceFrame);
      expect(document.getElementById(OUTPUT_ID)).toHaveTextContent(NEW_OUTPUT);
    },
  );
});
