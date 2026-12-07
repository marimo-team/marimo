/* Copyright 2026 Marimo. All rights reserved. */

import type * as Protocol from "@marimo-team/client/protocol";
import { renderHook } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import type { ReactNode } from "react";
import * as React from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MockModules, Mocks } from "@/__mocks__/common";
import { type ExecutionEntries, MockExecutions } from "@/__mocks__/executions";
import { cellId } from "@/__tests__/branded";
import { CellOutputId } from "@/core/cells/ids";
import type { CellOutput } from "@/core/executions";
import { defer } from "@/plugins/core/lazy-mount";
import { ProgressState } from "@/utils/progress";
import {
  captureTracker,
  updateCellOutputsWithScreenshots,
  useEnrichCellOutputs,
} from "../hooks";

// Mock html-to-image
vi.mock("html-to-image", () => ({
  toPng: vi.fn(),
}));

vi.mock("@/utils/Logger", () => ({ Logger: Mocks.quietLogger() }));

vi.mock("@/components/ui/use-toast", () => MockModules.toast());

const progress = ProgressState.indeterminate();

import { toPng } from "html-to-image";
import { toast } from "@/components/ui/use-toast";
import { Logger } from "@/utils/Logger";

describe("useEnrichCellOutputs", () => {
  let store: ReturnType<typeof createStore>;

  beforeEach(() => {
    vi.clearAllMocks();
    store = createStore();
    captureTracker.reset();
  });

  const wrapper = ({ children }: { children: ReactNode }) =>
    React.createElement(Provider, { store }, children);

  /** Make the host report `records` as the cells' results. */
  const setCellsRuntime = (records: ExecutionEntries) => {
    MockExecutions.seed(store, records);
  };

  /** A completed execution per cell that shows its `output`. */
  const createMockCellRuntimes = (
    cells: Record<string, { output: CellOutput | null }>,
  ): Array<Protocol.ExecutionOutput | Protocol.Output> =>
    Object.entries(cells).flatMap(([cellId, { output }]) =>
      output === null
        ? []
        : MockExecutions.shown(cellId, {
            mimetype: output.mimetype,
            data: String(output.data),
          }),
    );

  it("should return empty object when no cells need screenshots", async () => {
    vi.spyOn(document, "getElementById");

    // Set up cell runtimes with no text/html outputs
    setCellsRuntime(
      createMockCellRuntimes({
        "cell-1": {
          output: {
            channel: "output",
            mimetype: "text/plain",
            data: "Hello World",
            timestamp: 0,
          },
        },
      }),
    );

    const { result } = renderHook(() => useEnrichCellOutputs(), { wrapper });

    const takeScreenshots = result.current;
    const output = await takeScreenshots({ progress });

    expect(output).toEqual({});
    expect(document.getElementById).not.toHaveBeenCalled();
    expect(toPng).not.toHaveBeenCalled();
  });

  it("should capture screenshots for cells with text/html output", async () => {
    const cid = cellId("cell-1");
    const mockElement = document.createElement("div");
    const mockDataUrl = "data:image/png;base64,mockImageData";

    // Mock document.getElementById
    vi.spyOn(document, "getElementById").mockReturnValue(mockElement);
    vi.mocked(toPng).mockResolvedValue(mockDataUrl);

    setCellsRuntime(
      createMockCellRuntimes({
        [cid]: {
          output: {
            channel: "output",
            mimetype: "text/html",
            data: "<div>Chart</div>",
            timestamp: 0,
          },
        },
      }),
    );

    const { result } = renderHook(() => useEnrichCellOutputs(), { wrapper });

    const takeScreenshots = result.current;
    const output = await takeScreenshots({ progress });

    expect(document.getElementById).toHaveBeenCalledWith(
      CellOutputId.create(cid),
    );
    expect(toPng).toHaveBeenCalledWith(
      mockElement,
      expect.objectContaining({
        filter: expect.any(Function),
        onImageErrorHandler: expect.any(Function),
      }),
    );
    expect(output).toEqual({
      [cid]: ["image/png", mockDataUrl],
    });
  });

  it("should skip cells where output has not changed", async () => {
    const cid = cellId("cell-1");
    const mockElement = document.createElement("div");
    const mockDataUrl = "data:image/png;base64,mockImageData";
    const htmlData = "<div>Chart</div>";

    vi.spyOn(document, "getElementById").mockReturnValue(mockElement);
    vi.mocked(toPng).mockResolvedValue(mockDataUrl);

    setCellsRuntime(
      createMockCellRuntimes({
        [cid]: {
          output: {
            channel: "output",
            mimetype: "text/html",
            data: htmlData,
            timestamp: 0,
          },
        },
      }),
    );

    const { result, rerender } = renderHook(() => useEnrichCellOutputs(), {
      wrapper,
    });

    // First call - should capture
    let takeScreenshots = result.current;
    let output = await takeScreenshots({ progress });
    expect(output).toEqual({ [cid]: ["image/png", mockDataUrl] });
    expect(toPng).toHaveBeenCalledTimes(1);

    // Rerender to get updated atom state
    rerender();

    // Second call with same output - should not capture again
    takeScreenshots = result.current;
    output = await takeScreenshots({ progress });
    expect(output).toEqual({}); // Empty because output hasn't changed
    expect(toPng).toHaveBeenCalledTimes(1); // Still only 1 call
  });

  it("captures settled deferred output and retries remaining placeholders", async () => {
    const cid = cellId("cell-1");
    const element = document.createElement("div");
    element.innerHTML = '<div class="marimo-lazy-placeholder"></div>';
    const placeholder = element.firstElementChild!;
    const html = "<table><tbody><tr><td>Restored row</td></tr></tbody></table>";
    const dataUrl = "data:image/png;base64,table";
    vi.spyOn(document, "getElementById").mockReturnValue(element);
    vi.mocked(toPng).mockImplementation(async (root) => {
      expect(root.querySelector("td")?.textContent).toBe("Restored row");
      expect(root.querySelector(".marimo-lazy-placeholder")).toBeNull();
      return dataUrl;
    });
    setCellsRuntime([
      MockExecutions.shown(
        cid,
        { mimetype: "text/html", data: html },
        { run_id: null, runtime_id: null },
      ),
    ]);
    const { result } = renderHook(() => useEnrichCellOutputs(), { wrapper });

    // A placeholder that has not registered yet must remain eligible for capture.
    expect(await result.current({ progress })).toEqual({});
    expect(toPng).not.toHaveBeenCalled();

    vi.useFakeTimers();
    const cancel = defer(placeholder, () => {
      element.innerHTML = '<span role="status">Loading...</span>';
      setTimeout(() => {
        element.firstElementChild!.setAttribute("aria-busy", "false");
      }, 200);
      setTimeout(() => {
        element.innerHTML = html.replace("Restored row", "Loading row");
      }, 400);
      setTimeout(() => {
        element.querySelector("td")!.firstChild!.nodeValue = "Restored row";
      }, 600);
    });
    try {
      const capture = result.current({ progress });
      await vi.advanceTimersByTimeAsync(850);
      expect(toPng).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(100);
      expect(await capture).toEqual({
        [cid]: ["image/png", dataUrl],
      });
      expect(toPng).toHaveBeenCalledOnce();
      expect(await result.current({ progress })).toEqual({});
    } finally {
      cancel();
      vi.useRealTimers();
    }
  });

  it("should handle screenshot errors gracefully", async () => {
    const cid = cellId("cell-1");
    const mockElement = document.createElement("div");
    const error = new Error("Screenshot failed");

    vi.spyOn(document, "getElementById").mockReturnValue(mockElement);
    vi.mocked(toPng).mockRejectedValue(error);

    setCellsRuntime(
      createMockCellRuntimes({
        [cid]: {
          output: {
            channel: "output",
            mimetype: "text/html",
            data: "<div>Chart</div>",
            timestamp: 0,
          },
        },
      }),
    );

    const { result } = renderHook(() => useEnrichCellOutputs(), { wrapper });

    const takeScreenshots = result.current;
    const output = await takeScreenshots({ progress });

    expect(output).toEqual({}); // Failed screenshot should be filtered out
    expect(Logger.error).toHaveBeenCalledWith(
      `Error screenshotting cell ${cid}:`,
      error,
    );
  });

  it("should retry failed screenshots on next call", async () => {
    const cid = cellId("cell-1");
    const mockElement = document.createElement("div");
    const error = new Error("Screenshot failed");
    const mockDataUrl = "data:image/png;base64,retrySuccess";

    vi.spyOn(document, "getElementById").mockReturnValue(mockElement);
    // First call fails, second call succeeds
    vi.mocked(toPng)
      .mockRejectedValueOnce(error)
      .mockResolvedValueOnce(mockDataUrl);

    setCellsRuntime(
      createMockCellRuntimes({
        [cid]: {
          output: {
            channel: "output",
            mimetype: "text/html",
            data: "<div>Chart</div>",
            timestamp: 0,
          },
        },
      }),
    );

    const { result, rerender } = renderHook(() => useEnrichCellOutputs(), {
      wrapper,
    });

    // First call - screenshot fails
    let takeScreenshots = result.current;
    let output = await takeScreenshots({ progress });
    expect(output).toEqual({});
    expect(Logger.error).toHaveBeenCalled();

    rerender();

    // Second call - should retry since the first one failed
    takeScreenshots = result.current;
    output = await takeScreenshots({ progress });
    expect(output).toEqual({ [cid]: ["image/png", mockDataUrl] });
    expect(toPng).toHaveBeenCalledTimes(2);
  });

  it("should handle missing DOM elements", async () => {
    const cid = cellId("cell-1");

    vi.spyOn(document, "getElementById").mockReturnValue(null);

    setCellsRuntime(
      createMockCellRuntimes({
        [cid]: {
          output: {
            channel: "output",
            mimetype: "text/html",
            data: "<div>Chart</div>",
            timestamp: 0,
          },
        },
      }),
    );

    const { result } = renderHook(() => useEnrichCellOutputs(), { wrapper });

    const takeScreenshots = result.current;
    const output = await takeScreenshots({ progress });

    expect(output).toEqual({});
    expect(Logger.error).toHaveBeenCalledWith(
      `Output element not found for cell ${cid}`,
    );
    expect(toPng).not.toHaveBeenCalled();
  });

  it("should process multiple cells in parallel", async () => {
    const cell1 = "cell-1";
    const cell2 = "cell-2";
    const mockElement1 = document.createElement("div");
    const mockElement2 = document.createElement("div");
    const mockDataUrl1 = "data:image/png;base64,image1";
    const mockDataUrl2 = "data:image/png;base64,image2";

    vi.spyOn(document, "getElementById")
      .mockReturnValueOnce(mockElement1)
      .mockReturnValueOnce(mockElement2);

    vi.mocked(toPng)
      .mockResolvedValueOnce(mockDataUrl1)
      .mockResolvedValueOnce(mockDataUrl2);

    setCellsRuntime(
      createMockCellRuntimes({
        [cell1]: {
          output: {
            channel: "output",
            mimetype: "text/html",
            data: "<div>Chart 1</div>",
            timestamp: 0,
          },
        },
        [cell2]: {
          output: {
            channel: "output",
            mimetype: "text/html",
            data: "<div>Chart 2</div>",
            timestamp: 0,
          },
        },
      }),
    );

    const { result } = renderHook(() => useEnrichCellOutputs(), { wrapper });

    const takeScreenshots = result.current;
    const output = await takeScreenshots({ progress });

    expect(output).toEqual({
      [cell1]: ["image/png", mockDataUrl1],
      [cell2]: ["image/png", mockDataUrl2],
    });
    expect(toPng).toHaveBeenCalledTimes(2);
  });

  it("should filter out null results from failed screenshots", async () => {
    // Setup: one successful, one failed screenshot
    const cell1 = "cell-1";
    const cell2 = "cell-2";
    const mockElement1 = document.createElement("div");
    const mockDataUrl = "data:image/png;base64,image1";

    vi.spyOn(document, "getElementById")
      .mockReturnValueOnce(mockElement1)
      .mockReturnValueOnce(null); // Second cell fails to find element

    vi.mocked(toPng).mockResolvedValue(mockDataUrl);

    setCellsRuntime(
      createMockCellRuntimes({
        [cell1]: {
          output: {
            channel: "output",
            mimetype: "text/html",
            data: "<div>Chart 1</div>",
            timestamp: 0,
          },
        },
        [cell2]: {
          output: {
            channel: "output",
            mimetype: "text/html",
            data: "<div>Chart 2</div>",
            timestamp: 0,
          },
        },
      }),
    );

    const { result } = renderHook(() => useEnrichCellOutputs(), { wrapper });

    const takeScreenshots = result.current;
    const output = await takeScreenshots({ progress });

    // Only the successful screenshot should be in the result
    expect(output).toEqual({
      [cell1]: ["image/png", mockDataUrl],
    });
    expect(Logger.error).toHaveBeenCalledWith(
      `Output element not found for cell ${cell2}`,
    );
  });

  it("should only capture screenshots for cells with changed output", async () => {
    const cid = cellId("cell-1");
    const mockElement = document.createElement("div");
    const mockDataUrl1 = "data:image/png;base64,image1";
    const mockDataUrl2 = "data:image/png;base64,image2";

    vi.spyOn(document, "getElementById").mockReturnValue(mockElement);
    vi.mocked(toPng)
      .mockResolvedValueOnce(mockDataUrl1)
      .mockResolvedValueOnce(mockDataUrl2);

    // First call - cell should be captured
    setCellsRuntime(
      createMockCellRuntimes({
        [cid]: {
          output: {
            channel: "output",
            mimetype: "text/html",
            data: "<div>Chart v1</div>",
            timestamp: 0,
          },
        },
      }),
    );

    const { result, rerender } = renderHook(() => useEnrichCellOutputs(), {
      wrapper,
    });

    // First screenshot
    let takeScreenshots = result.current;
    let output = await takeScreenshots({ progress });
    expect(output).toEqual({ [cid]: ["image/png", mockDataUrl1] });

    // Second call - same output, should not be captured
    rerender();
    takeScreenshots = result.current;
    output = await takeScreenshots({ progress });
    expect(output).toEqual({});

    // Third call - output changed, should be captured
    setCellsRuntime(
      createMockCellRuntimes({
        [cid]: {
          output: {
            channel: "output",
            mimetype: "text/html",
            data: "<div>Chart v2</div>", // Changed!
            timestamp: 0,
          },
        },
      }),
    );

    rerender();
    takeScreenshots = result.current;
    output = await takeScreenshots({ progress });
    expect(output).toEqual({ [cid]: ["image/png", mockDataUrl2] });
    expect(toPng).toHaveBeenCalledTimes(2);
  });

  it("should ignore cells with non-text/html mimetype", async () => {
    vi.spyOn(document, "getElementById");

    setCellsRuntime(
      createMockCellRuntimes({
        "cell-1": {
          output: {
            channel: "output",
            mimetype: "application/json",
            data: '{"key": "value"}',
            timestamp: 0,
          },
        },
        "cell-2": {
          output: {
            channel: "output",
            mimetype: "text/plain",
            data: "Plain text",
            timestamp: 0,
          },
        },
        "cell-3": {
          output: {
            channel: "output",
            mimetype: "image/png",
            data: "data:image/png;base64,existing",
            timestamp: 0,
          },
        },
      }),
    );

    const { result } = renderHook(() => useEnrichCellOutputs(), { wrapper });

    const takeScreenshots = result.current;
    const output = await takeScreenshots({ progress });

    // None of these should trigger screenshots
    expect(output).toEqual({});
    expect(document.getElementById).not.toHaveBeenCalled();
    expect(toPng).not.toHaveBeenCalled();
  });

  it("should ignore cells with null or undefined output", async () => {
    vi.spyOn(document, "getElementById");

    setCellsRuntime(
      createMockCellRuntimes({
        "cell-1": {
          output: null,
        },
        "cell-2": {
          output: null,
        },
      }),
    );

    const { result } = renderHook(() => useEnrichCellOutputs(), { wrapper });

    const takeScreenshots = result.current;
    const output = await takeScreenshots({ progress });

    expect(output).toEqual({});
    expect(document.getElementById).not.toHaveBeenCalled();
    expect(toPng).not.toHaveBeenCalled();
  });

  it("should return correctly formatted result with CellId and tuple", async () => {
    // Expected format: Record<CellId, ["image/png", string]>
    const cid = cellId("test-cell");
    const mockElement = document.createElement("div");
    const mockDataUrl = "data:image/png;base64,testData";

    vi.spyOn(document, "getElementById").mockReturnValue(mockElement);
    vi.mocked(toPng).mockResolvedValue(mockDataUrl);

    setCellsRuntime(
      createMockCellRuntimes({
        [cid]: {
          output: {
            channel: "output",
            mimetype: "text/html",
            data: "<div>Content</div>",
            timestamp: 0,
          },
        },
      }),
    );

    const { result } = renderHook(() => useEnrichCellOutputs(), { wrapper });

    const takeScreenshots = result.current;
    const output = await takeScreenshots({ progress });

    // Verify the exact return type structure
    expect(output).toHaveProperty(cid);
    const cellOutput = output[cid];
    expect(cellOutput).toEqual(["image/png", mockDataUrl]);
  });
});

describe("updateCellOutputsWithScreenshots", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("should call updateCellOutputs when there are screenshots", async () => {
    const cid = cellId("cell-1");
    const mockScreenshots = {
      [cid]: ["image/png", "data:image/png;base64,test"] as [
        "image/png",
        string,
      ],
    };

    const takeScreenshots = vi.fn().mockResolvedValue(mockScreenshots);
    const updateCellOutputs = vi.fn().mockResolvedValue(null);

    await updateCellOutputsWithScreenshots({
      takeScreenshots,
      updateCellOutputs,
    });

    expect(takeScreenshots).toHaveBeenCalledTimes(1);
    expect(updateCellOutputs).toHaveBeenCalledTimes(1);
    expect(updateCellOutputs).toHaveBeenCalledWith({
      cellIdsToOutput: mockScreenshots,
    });
  });

  it("should not call updateCellOutputs when there are no screenshots", async () => {
    const takeScreenshots = vi.fn().mockResolvedValue({});
    const updateCellOutputs = vi.fn().mockResolvedValue(null);

    await updateCellOutputsWithScreenshots({
      takeScreenshots,
      updateCellOutputs,
    });

    expect(takeScreenshots).toHaveBeenCalledTimes(1);
    expect(updateCellOutputs).not.toHaveBeenCalled();
  });

  it("should handle multiple cell screenshots", async () => {
    const cell1 = "cell-1";
    const cell2 = "cell-2";
    const mockScreenshots = {
      [cell1]: ["image/png", "data:image/png;base64,image1"] as [
        "image/png",
        string,
      ],
      [cell2]: ["image/png", "data:image/png;base64,image2"] as [
        "image/png",
        string,
      ],
    };

    const takeScreenshots = vi.fn().mockResolvedValue(mockScreenshots);
    const updateCellOutputs = vi.fn().mockResolvedValue(null);

    await updateCellOutputsWithScreenshots({
      takeScreenshots,
      updateCellOutputs,
    });

    expect(updateCellOutputs).toHaveBeenCalledWith({
      cellIdsToOutput: mockScreenshots,
    });
  });

  it("should catch errors from takeScreenshots and show toast", async () => {
    const error = new Error("Screenshot failed");
    const takeScreenshots = vi.fn().mockRejectedValue(error);
    const updateCellOutputs = vi.fn().mockResolvedValue(null);

    // Should not throw - errors are caught and shown via toast
    await updateCellOutputsWithScreenshots({
      takeScreenshots,
      updateCellOutputs,
    });

    expect(updateCellOutputs).not.toHaveBeenCalled();
    expect(Logger.error).toHaveBeenCalledWith(
      "Error updating cell outputs with screenshots:",
      error,
    );
    expect(toast).toHaveBeenCalledWith({
      title: "Failed to capture cell outputs",
      description: "Some outputs may be missing from the export. Continuing.",
      variant: "danger",
    });
  });

  it("should catch errors from updateCellOutputs and show toast", async () => {
    const cid = cellId("cell-1");
    const mockScreenshots = {
      [cid]: ["image/png", "data:image/png;base64,test"] as [
        "image/png",
        string,
      ],
    };
    const error = new Error("Update failed");

    const takeScreenshots = vi.fn().mockResolvedValue(mockScreenshots);
    const updateCellOutputs = vi.fn().mockRejectedValue(error);

    // Should not throw - errors are caught and shown via toast
    await updateCellOutputsWithScreenshots({
      takeScreenshots,
      updateCellOutputs,
    });

    expect(Logger.error).toHaveBeenCalledWith(
      "Error updating cell outputs with screenshots:",
      error,
    );
    expect(toast).toHaveBeenCalledWith({
      title: "Failed to capture cell outputs",
      description: "Some outputs may be missing from the export. Continuing.",
      variant: "danger",
    });
  });
});
