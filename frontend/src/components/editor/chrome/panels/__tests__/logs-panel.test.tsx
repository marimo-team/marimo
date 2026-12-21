/* Copyright 2026 Marimo. All rights reserved. */

import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { appendCellLogs, LOG_CHUNK_SIZE } from "@/core/cells/cell-log-chunks";
import * as cellLogs from "@/core/cells/logs";
import type { CellLog } from "@/core/cells/logs";
import { LogViewer } from "../logs-panel";

describe("LogViewer", () => {
  it("labels logs that came from a language server instead of a cell", () => {
    const logs: CellLog[] = [
      {
        timestamp: 0,
        level: "stderr",
        message: "pylsp failed to start",
        source: { type: "lsp", name: "pylsp" },
      },
    ];

    render(<LogViewer logs={[logs]} />);

    expect(screen.getByText("(lsp:pylsp)")).toBeInTheDocument();
    expect(screen.getByText("pylsp failed to start")).toBeInTheDocument();
    expect(screen.getByText("STDERR")).toBeInTheDocument();
  });

  it("continues row numbers without formatting a full chunk again", () => {
    const log: CellLog = {
      timestamp: 1,
      level: "stdout",
      message: "message",
      source: { type: "lsp", name: "pylsp" },
    };
    const logs = appendCellLogs(
      [],
      Array.from({ length: LOG_CHUNK_SIZE }, () => log),
    );
    const { rerender } = render(<LogViewer logs={logs} />);
    const format = vi.spyOn(cellLogs, "formatLogTimestamp");
    try {
      rerender(<LogViewer logs={appendCellLogs(logs, [log])} />);
      expect(format).toHaveBeenCalledTimes(1);
      expect(screen.getByText(String(LOG_CHUNK_SIZE + 1))).toBeInTheDocument();
    } finally {
      format.mockRestore();
    }
  });
});
