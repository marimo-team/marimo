/* Copyright 2026 Marimo. All rights reserved. */

import type {
  Analysis,
  AnalysisEvent,
  Execution,
  ExecutionMessage,
  ExecutionRemovedEvent,
  NotebookStreamEvent,
} from "@marimo-team/client/protocol";

type SessionMessage =
  | NotebookStreamEvent
  | { event: "cleanup"; cells: string[] }
  | { event: "marimo"; data: unknown }
  | (Omit<AnalysisEvent, "event"> & {
      event: "analysis.patch";
      removed: string[];
    })
  | (Omit<ExecutionMessage, "execution"> & {
      event: "execution.state";
      id?: string;
      execution_id: string;
      removal?: ExecutionRemovedEvent;
      state: Execution["state"];
    });

/** Rebuild ordinary host events from the records sent on one socket. */
export class SessionFrameDecoder {
  private analysis?: Analysis;
  private pending = new Map<string, Execution>();

  private expand(frame: SessionMessage): unknown {
    switch (frame?.event) {
      case "reset":
        this.analysis = undefined;
        this.pending.clear();
        break;
      case "analysis.patch": {
        if (!this.analysis) {
          throw new Error("Analysis patch without a base record");
        }
        const { analysis } = frame.data;
        let cells = this.analysis.cells;
        if (frame.removed.length || Object.keys(analysis.cells).length) {
          cells = { ...cells, ...analysis.cells };
          for (const key of frame.removed) {
            Reflect.deleteProperty(cells, key);
          }
        }
        this.analysis = { ...analysis, cells };
        return {
          id: frame.id,
          event: "analysis",
          data: { ...frame.data, analysis: this.analysis },
        };
      }
      case "analysis":
        this.analysis = frame.data.analysis;
        break;
      case "execution.state": {
        const { id, execution_id, state, time, request_id } = frame;
        const base = this.pending.get(execution_id);
        if (!base) {
          throw new Error("Execution state without a base record");
        }
        const execution = { ...base, state };
        if (state.status === "completed") {
          this.pending.delete(execution_id);
        }
        return {
          event: "execution",
          id,
          data: { time, request_id, execution },
        };
      }
      case "execution":
        if (frame.data.execution.state.status !== "completed") {
          this.pending.set(frame.data.execution.id, frame.data.execution);
        }
        break;
      case "execution.removed":
        this.pending.delete(frame.data.id);
        break;
    }
    return frame;
  }

  public decode(batch: SessionMessage[], message: (event: unknown) => void) {
    for (const frame of batch) {
      if (frame?.event === "cleanup") {
        for (const cell_id of frame.cells) {
          message({
            event: "marimo",
            data: { marimo: { op: "remove-ui-elements", cell_id } },
          });
        }
      } else {
        message(this.expand(frame));
        if (frame?.event === "execution.state" && frame.removal) {
          message(this.expand(frame.removal));
        }
      }
    }
  }
}
