/* Copyright 2026 Marimo. All rights reserved. */
// @vitest-environment jsdom

import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { asMock, MockModules, Mocks, SetupMocks } from "@/__mocks__/common";
import { cellId } from "@/__tests__/branded";
import type { CellActions } from "@/core/cells/actions";
import { useCellClipboard } from "../clipboard";

// Mock dependencies
vi.mock("@/components/ui/use-toast", () => MockModules.toast());

vi.mock("@/core/cells/actions", () => ({
  useCellActions: vi.fn(),
}));
vi.mock("@/core/cells/cells", () => ({
  getNotebook: vi.fn(),
}));

vi.mock("@/utils/Logger", () => ({
  Logger: Mocks.quietLogger(),
}));

const mockClearPendingCut = vi.hoisted(() => vi.fn());
vi.mock("@/core/cells/pending-cut-service", () => ({
  usePendingCutActions: () => ({
    markForCut: vi.fn(),
    clear: mockClearPendingCut,
  }),
  usePendingCutState: () => ({
    cellIds: new Set(),
  }),
}));

import { MockNotebook } from "@/__mocks__/notebook";
import { toast } from "@/components/ui/use-toast";
import { useCellActions } from "@/core/cells/actions";
import { getNotebook } from "@/core/cells/cells";
import { Logger } from "@/utils/Logger";

describe("useCellClipboard", () => {
  const [mockCellId1, mockCellId2] = MockNotebook.cellIds();
  const mockCellCode1 = "print('hello world')";
  const mockCellCode2 = "x = 42";
  const mockCreateCell = vi.fn();

  const mockClipboard = Mocks.clipboard();

  beforeEach(() => {
    vi.clearAllMocks();

    SetupMocks.clipboard(mockClipboard);

    // Setup default clipboard mock implementations
    mockClipboard.write.mockResolvedValue(undefined);
    mockClipboard.writeText.mockResolvedValue(undefined);
    mockClipboard.read.mockResolvedValue([]);
    mockClipboard.readText.mockResolvedValue("");

    // Setup default mocks
    asMock(getNotebook).mockReturnValue(
      MockNotebook.notebookState({
        cells: {
          [mockCellId1]: {
            code: mockCellCode1,
            name: "test-cell-1",
          },
          [mockCellId2]: {
            code: mockCellCode2,
            name: "test-cell-2",
          },
        },
      }),
    );

    asMock(useCellActions).mockReturnValue({
      createCell: mockCreateCell,
    } as unknown as CellActions);
  });

  it.each(["copyCells", "cutCells"] as const)(
    "%s leaves the clipboard alone when any selected source is withheld",
    async (operation) => {
      asMock(getNotebook).mockReturnValue(
        MockNotebook.notebookState({
          cells: { [mockCellId1]: { code: "" }, [mockCellId2]: { code: null } },
        }),
      );
      const { result } = renderHook(() => useCellClipboard());
      await act(() => result.current[operation]([mockCellId1, mockCellId2]));
      expect(mockClipboard.write).not.toHaveBeenCalled();
      expect(mockClipboard.writeText).not.toHaveBeenCalled();
    },
  );

  describe("copyCells", () => {
    it("should copy single cell to clipboard with custom mimetype and plain text", async () => {
      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.copyCells([mockCellId1]);
      });

      expect(mockClipboard.write).toHaveBeenCalledWith([
        expect.objectContaining({
          types: ["web application/x-marimo-cell", "text/plain"],
        }),
      ]);

      expect(toast).toHaveBeenCalledWith({
        title: "Cell copied",
        description: "Cell has been copied to clipboard.",
      });
    });

    it("should copy multiple cells to clipboard with custom mimetype and plain text", async () => {
      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.copyCells([mockCellId1, mockCellId2]);
      });

      expect(mockClipboard.write).toHaveBeenCalledWith([
        expect.objectContaining({
          types: ["web application/x-marimo-cell", "text/plain"],
        }),
      ]);

      expect(toast).toHaveBeenCalledWith({
        title: "2 cells copied",
        description: "2 cells have been copied to clipboard.",
      });
    });

    it("should not write when no cells found", async () => {
      asMock(getNotebook).mockReturnValue(MockNotebook.notebookState());

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.copyCells([mockCellId1]);
      });

      expect(mockClipboard.write).not.toHaveBeenCalled();
    });

    it("should not write when empty cell list provided", async () => {
      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.copyCells([]);
      });

      expect(mockClipboard.write).not.toHaveBeenCalled();
    });

    it("should fallback to writeText when clipboard.write fails for single cell", async () => {
      mockClipboard.write.mockRejectedValue(new Error("Write failed"));
      mockClipboard.writeText.mockResolvedValue(undefined);

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.copyCells([mockCellId1]);
      });

      expect(mockClipboard.write).toHaveBeenCalled();
      expect(mockClipboard.writeText).toHaveBeenCalledWith(mockCellCode1);
      expect(toast).toHaveBeenCalledWith({
        title: "Cell copied",
        description: "Cell has been copied to clipboard.",
      });
    });

    it("should fallback to writeText when clipboard.write fails for multiple cells", async () => {
      mockClipboard.write.mockRejectedValue(new Error("Write failed"));
      mockClipboard.writeText.mockResolvedValue(undefined);

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.copyCells([mockCellId1, mockCellId2]);
      });

      expect(mockClipboard.write).toHaveBeenCalled();
      expect(mockClipboard.writeText).toHaveBeenCalledWith(
        `${mockCellCode1}\n\n${mockCellCode2}`,
      );
      expect(toast).toHaveBeenCalledWith({
        title: "2 cells copied",
        description: "2 cells have been copied to clipboard.",
      });
    });

    it("should show error toast when both clipboard methods fail", async () => {
      mockClipboard.write.mockRejectedValue(new Error("Write failed"));
      mockClipboard.writeText.mockRejectedValue(new Error("WriteText failed"));

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.copyCells([mockCellId1]);
      });

      expect(Logger.error).toHaveBeenCalledWith(
        "Failed to copy cells to clipboard",
        expect.any(Error),
      );
    });

    it("should filter out non-existent cells", async () => {
      const nonExistentCellId = cellId("non-existent");

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.copyCells([mockCellId1, nonExistentCellId]);
      });

      expect(mockClipboard.write).toHaveBeenCalledWith([
        expect.objectContaining({
          types: ["web application/x-marimo-cell", "text/plain"],
        }),
      ]);

      expect(toast).toHaveBeenCalledWith({
        title: "Cell copied",
        description: "Cell has been copied to clipboard.",
      });
    });

    it("should clear pending cut when copy succeeds", async () => {
      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.copyCells([mockCellId1]);
      });

      expect(mockClearPendingCut).toHaveBeenCalled();
    });

    it("should clear pending cut when copy falls back to writeText", async () => {
      mockClipboard.write.mockRejectedValue(new Error("Write failed"));
      mockClipboard.writeText.mockResolvedValue(undefined);

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.copyCells([mockCellId1]);
      });

      expect(mockClearPendingCut).toHaveBeenCalled();
    });
  });

  describe("cutCells", () => {
    it("should cut single cell to clipboard with custom mimetype and plain text", async () => {
      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.cutCells([mockCellId1]);
      });

      expect(mockClipboard.write).toHaveBeenCalledWith([
        expect.objectContaining({
          types: ["web application/x-marimo-cell", "text/plain"],
        }),
      ]);
    });

    it("should cut multiple cells to clipboard with custom mimetype and plain text", async () => {
      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.cutCells([mockCellId1, mockCellId2]);
      });

      expect(mockClipboard.write).toHaveBeenCalledWith([
        expect.objectContaining({
          types: ["web application/x-marimo-cell", "text/plain"],
        }),
      ]);
    });

    it("should not write when no cells found", async () => {
      asMock(getNotebook).mockReturnValue(MockNotebook.notebookState());

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.cutCells([mockCellId1]);
      });

      expect(mockClipboard.write).not.toHaveBeenCalled();
    });

    it("should fallback to writeText when clipboard.write fails", async () => {
      mockClipboard.write.mockRejectedValue(new Error("Write failed"));
      mockClipboard.writeText.mockResolvedValue(undefined);

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.cutCells([mockCellId1]);
      });

      expect(mockClipboard.write).toHaveBeenCalled();
      expect(mockClipboard.writeText).toHaveBeenCalledWith(mockCellCode1);
    });

    it("should show error toast when both clipboard methods fail", async () => {
      mockClipboard.write.mockRejectedValue(new Error("Write failed"));
      mockClipboard.writeText.mockRejectedValue(new Error("WriteText failed"));

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.cutCells([mockCellId1]);
      });

      expect(Logger.error).toHaveBeenCalledWith(
        "Failed to cut cells to clipboard",
        expect.any(Error),
      );
    });
  });

  describe("pasteCell", () => {
    it("should paste single cell from custom mimetype", async () => {
      const clipboardData = {
        cells: [{ code: "x = 42" }],
        version: "1.0",
      };

      const mockItem = {
        types: ["web application/x-marimo-cell"],
        getType: vi.fn().mockResolvedValue(
          new Blob([JSON.stringify(clipboardData)], {
            type: "web application/x-marimo-cell",
          }),
        ),
      };

      mockClipboard.read.mockResolvedValue([mockItem]);

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.pasteAtCell(mockCellId1);
      });

      expect(mockCreateCell).toHaveBeenCalledWith({
        after: mockCellId1,
        code: "x = 42",
        config: {},
      });
    });

    it("drops the copied column so the cell joins the column it is pasted into", async () => {
      const clipboardData = {
        cells: [{ code: "x = 42", config: { column: 1, hide_code: true } }],
        version: "1.0",
      };

      const mockItem = {
        types: ["web application/x-marimo-cell"],
        getType: vi.fn().mockResolvedValue(
          new Blob([JSON.stringify(clipboardData)], {
            type: "web application/x-marimo-cell",
          }),
        ),
      };

      mockClipboard.read.mockResolvedValue([mockItem]);

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.pasteAtCell(mockCellId1);
      });

      expect(mockCreateCell).toHaveBeenCalledWith({
        after: mockCellId1,
        code: "x = 42",
        config: { hide_code: true },
      });
    });

    it("should paste multiple cells from custom mimetype", async () => {
      const clipboardData = {
        cells: [
          { code: "x = 42" },
          { code: "y = x * 2" },
          { code: "print(y)" },
        ],
        version: "1.0",
      };

      const mockItem = {
        types: ["web application/x-marimo-cell"],
        getType: vi.fn().mockResolvedValue(
          new Blob([JSON.stringify(clipboardData)], {
            type: "web application/x-marimo-cell",
          }),
        ),
      };

      mockClipboard.read.mockResolvedValue([mockItem]);

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.pasteAtCell(mockCellId1);
      });

      expect(mockCreateCell).toHaveBeenCalledTimes(3);
      expect(mockCreateCell).toHaveBeenNthCalledWith(3, {
        after: mockCellId1,
        code: "x = 42",
        config: {},
      });
      expect(mockCreateCell).toHaveBeenNthCalledWith(2, {
        after: mockCellId1,
        code: "y = x * 2",
        config: {},
      });
      expect(mockCreateCell).toHaveBeenNthCalledWith(1, {
        after: mockCellId1,
        code: "print(y)",
        config: {},
      });
    });

    it("should fallback to plain text when custom mimetype fails", async () => {
      const mockItem = {
        types: ["text/plain"],
        getType: vi.fn().mockRejectedValue(new Error("Parse failed")),
      };

      mockClipboard.read.mockResolvedValue([mockItem]);
      mockClipboard.readText.mockResolvedValue("plain text code");

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.pasteAtCell(mockCellId1);
      });

      expect(mockCreateCell).toHaveBeenCalledWith({
        after: mockCellId1,
        code: "plain text code",
      });
    });

    it("should handle invalid clipboard data gracefully", async () => {
      const mockItem = {
        types: ["web application/x-marimo-cell"],
        getType: vi.fn().mockResolvedValue(
          new Blob(["invalid json"], {
            type: "web application/x-marimo-cell",
          }),
        ),
      };

      mockClipboard.read.mockResolvedValue([mockItem]);
      mockClipboard.readText.mockResolvedValue("fallback text");

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.pasteAtCell(mockCellId1);
      });

      expect(Logger.warn).toHaveBeenCalledWith(
        "Failed to parse clipboard cell data",
        expect.any(Error),
      );
      expect(mockCreateCell).toHaveBeenCalledWith({
        after: mockCellId1,
        code: "fallback text",
      });
    });

    it("should show error toast when clipboard is empty", async () => {
      mockClipboard.read.mockResolvedValue([]);
      mockClipboard.readText.mockResolvedValue("");

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.pasteAtCell(mockCellId1);
      });

      expect(toast).toHaveBeenCalledWith({
        title: "Nothing to paste",
        description: "No cell or text found in clipboard.",
        variant: "danger",
      });
    });

    it("should show error toast when clipboard read fails", async () => {
      mockClipboard.read.mockRejectedValue(new Error("Read failed"));

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.pasteAtCell(mockCellId1);
      });

      expect(Logger.error).toHaveBeenCalledWith(
        "Failed to paste from clipboard",
        expect.any(Error),
      );
      expect(toast).toHaveBeenCalledWith({
        title: "Paste failed",
        description: "Failed to read from clipboard",
        variant: "danger",
      });
    });

    it("should handle whitespace-only clipboard text", async () => {
      mockClipboard.read.mockResolvedValue([]);
      mockClipboard.readText.mockResolvedValue("   \n\t  ");

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.pasteAtCell(mockCellId1);
      });

      expect(toast).toHaveBeenCalledWith({
        title: "Nothing to paste",
        description: "No cell or text found in clipboard.",
        variant: "danger",
      });
    });

    it("should handle clipboard data with wrong version", async () => {
      const clipboardData = {
        cells: [{ code: "x = 42" }],
        version: "2.0", // Wrong version
      };

      const mockItem = {
        types: ["web application/x-marimo-cell"],
        getType: vi.fn().mockResolvedValue(
          new Blob([JSON.stringify(clipboardData)], {
            type: "web application/x-marimo-cell",
          }),
        ),
      };

      mockClipboard.read.mockResolvedValue([mockItem]);
      mockClipboard.readText.mockResolvedValue("fallback text");

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.pasteAtCell(mockCellId1);
      });

      expect(Logger.warn).toHaveBeenCalledWith(
        "Failed to parse clipboard cell data",
        expect.any(Error),
      );
      expect(mockCreateCell).toHaveBeenCalledWith({
        after: mockCellId1,
        code: "fallback text",
      });
    });

    it("should handle empty cells array", async () => {
      const clipboardData = {
        cells: [],
        version: "1.0",
      };

      const mockItem = {
        types: ["web application/x-marimo-cell"],
        getType: vi.fn().mockResolvedValue(
          new Blob([JSON.stringify(clipboardData)], {
            type: "web application/x-marimo-cell",
          }),
        ),
      };

      mockClipboard.read.mockResolvedValue([mockItem]);
      mockClipboard.readText.mockResolvedValue("fallback text");

      const { result } = renderHook(() => useCellClipboard());

      await act(async () => {
        await result.current.pasteAtCell(mockCellId1);
      });

      expect(mockCreateCell).toHaveBeenCalledWith({
        after: mockCellId1,
        code: "fallback text",
      });
    });
  });
});
