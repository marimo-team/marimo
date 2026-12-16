/* Copyright 2026 Marimo. All rights reserved. */

import type {
  CellId,
  ExecutionSkippedOutcomeOutput,
} from "@marimo-team/client/protocol";
import {
  Ban,
  Circle,
  CircleStop,
  CircleX,
  Keyboard,
  LoaderCircle,
} from "lucide-react";
import { type CSSProperties, memo, useMemo } from "react";
import { formatLogTimestamp } from "@/core/cells/logs";
import { formatElapsedTime } from "@/utils/time";
import { TraceCellLink } from "./trace-cell-link";
import type { BarLayout } from "./timeline/animation";
import type { TraceRow } from "./use-run-trace";

const states = {
  queued: { label: "Queued", Icon: Circle },
  running: { label: "Running", Icon: LoaderCircle },
  waiting: { label: "Waiting for input", Icon: Keyboard },
  succeeded: { label: "Succeeded", Icon: Circle },
  failed: { label: "Failed", Icon: CircleX },
  skipped: { label: "Skipped", Icon: Ban },
  cancelled: { label: "Cancelled", Icon: CircleStop },
};

/** Show one cell execution. A row can show its status before a timed bar is available. */
export const ExecutionRow = memo(function ExecutionRow({
  record,
  cellId,
  timestampMs,
  codePreview,
  isWaitingForInput,
  causeCellId,
  offsetMs,
  widthMs,
  elapsedMs,
}: TraceRow & Partial<BarLayout>) {
  const { state, caused_by_id: causeId } = record;
  const status =
    state.status === "completed"
      ? state.outcome
      : ({ kind: isWaitingForInput ? "waiting" : state.status } as const);
  const { label, Icon } = states[status.kind];

  const message =
    status.kind === "failed"
      ? status.error.message
      : status.kind === "skipped"
        ? status.message
        : undefined;
  const description = message ? `${label} · ${message}` : label;
  const codeLine = codePreview.trimStart().split("\n", 1)[0].trimEnd();
  const time = useMemo(
    () =>
      timestampMs === null ? undefined : formatLogTimestamp(timestampMs / 1000),
    [timestampMs],
  );
  return (
    <li
      className="trace-row"
      data-status={status.kind}
      title={`Execution ${record.id}`}
    >
      <span className="trace-node" title={description}>
        <Icon
          size={12}
          aria-hidden="true"
          className={
            status.kind === "running" && elapsedMs !== undefined
              ? "motion-safe:animate-spin"
              : undefined
          }
        />
      </span>
      <span className="trace-cell truncate" title={codePreview}>
        <TraceCellLink cellId={cellId} className="max-w-full truncate" />
        {status.kind === "waiting" ? (
          <span className="trace-input-status @max-[52rem]/tracing:sr-only">
            {label}
          </span>
        ) : (
          codeLine && (
            <code className="trace-code truncate font-mono">{codeLine}</code>
          )
        )}
      </span>
      <span className="trace-track" title={message || time}>
        {status.kind === "skipped" ? (
          <SkipReason cellId={cellId} outcome={status} />
        ) : (
          widthMs !== undefined && (
            <span
              className="trace-fill"
              aria-hidden="true"
              style={
                {
                  "--trace-offset": offsetMs,
                  "--trace-width": widthMs,
                } as CSSProperties
              }
            />
          )
        )}
      </span>
      {status.kind !== "waiting" && <span className="sr-only">{label}</span>}
      {elapsedMs !== undefined && (
        <span className="trace-elapsed" title={description}>
          {formatElapsedTime(elapsedMs)}
        </span>
      )}
      {causeId !== null && (
        <span
          className="trace-cause truncate"
          title={`Caused by execution ${causeId}`}
        >
          Caused by{" "}
          {causeCellId === null ? (
            "scratch code"
          ) : causeCellId === undefined ? (
            `execution ${causeId}`
          ) : (
            <TraceCellLink cellId={causeCellId} />
          )}
        </span>
      )}
    </li>
  );
});

function SkipReason({
  cellId,
  outcome,
}: {
  cellId: CellId;
  outcome: ExecutionSkippedOutcomeOutput;
}) {
  const upstream = outcome.related.find((cell) => cell.cell_id !== cellId);
  const reason =
    outcome.reason === "upstream-failed"
      ? "Upstream failure"
      : outcome.reason === "upstream-stopped"
        ? "Intentional stop"
        : null;
  return (
    <span className="trace-skip-reason">
      {reason && upstream ? (
        <>
          <span className="truncate" title={upstream.message || reason}>
            {upstream.message || reason} in{" "}
          </span>
          <TraceCellLink
            cellId={upstream.cell_id}
            className="max-w-full shrink-0 truncate"
          />
        </>
      ) : (
        <span className="truncate">{outcome.message || reason}</span>
      )}
    </span>
  );
}
