/* Copyright 2026 Marimo. All rights reserved. */

import type { RunId } from "@marimo-team/client/protocol";
import { ChevronDown, ChevronRight, XIcon } from "lucide-react";
import { useMemo, useState } from "react";
import { useAtomValue } from "jotai";
import {
  type RetainedRun,
  hostTimeOriginAtom,
} from "@/components/tracing/run-history-store";
import { useInterval } from "@/hooks/useInterval";
import { capitalize } from "@/utils/strings";
import { formatElapsedTime } from "@/utils/time";
import { RunTimeline } from "./run-timeline";
import { parseHostTimestamp } from "@/components/tracing/timestamp";
import { useRunState } from "./use-run-trace";

function formatExecutionCount(
  executions: RetainedRun["executions"],
  isRunning: boolean,
) {
  let total = 0;
  let finished = 0;
  for (const { record } of executions.values()) {
    if (record.cell_id !== null) {
      total++;
      if (record.state.status === "completed") {
        finished++;
      }
    }
  }
  return isRunning && finished < total
    ? `${finished} of ${total} finished`
    : `${total} ${total === 1 ? "execution" : "executions"}`;
}

/** Expand the newest run by default and preserve an explicit choice for each run. */
export function RunSection({
  run,
  isNewest,
  onDismiss,
}: {
  run: RetainedRun;
  isNewest: boolean;
  onDismiss: (id: RunId) => void;
}) {
  const [expandedOverride, setExpandedOverride] = useState<boolean>();
  const isExpanded = expandedOverride ?? isNewest;
  const Chevron = isExpanded ? ChevronDown : ChevronRight;
  const hostTimeOriginMs = useAtomValue(hostTimeOriginAtom);
  const state = useRunState(run.run);
  const status =
    state?.status === "completed" ? state.outcome.kind : state?.status;
  const count = useMemo(
    () => formatExecutionCount(run.executions, status === "running"),
    [run.executions, status],
  );
  const shortId = run.id.replace(/^run-(?=.)/, "").slice(0, 8);
  const startedAt =
    state && state.status !== "queued" ? state.started_at : null;
  const startedAtMs = parseHostTimestamp(startedAt);
  const duration =
    startedAtMs !== null &&
    (state?.status === "completed"
      ? formatElapsedTime(
          Math.max(0, parseHostTimestamp(state.completed_at) - startedAtMs),
        )
      : hostTimeOriginMs !== null && (
          <LiveDuration monotonicStartMs={startedAtMs - hostTimeOriginMs} />
        ));
  const time = startedAt ?? run.createdAt;
  const details = `Run ID ${run.id}\n${startedAt ? "Started" : "Created"} ${new Date(time).toLocaleString()}`;
  return (
    <section className="trace-run border-b py-1 last:border-0">
      <div className="trace-run-header group">
        <button
          type="button"
          aria-expanded={isExpanded}
          title={details}
          onClick={() => setExpandedOverride(!isExpanded)}
          className="trace-run-toggle rounded py-1 text-start"
        >
          <Chevron size={12} className="trace-node" aria-hidden="true" />
          <span className="trace-run-summary">
            <span className="sr-only">Run</span>{" "}
            <code className="truncate font-mono font-medium">{shortId}</code>{" "}
            <span className="trace-run-count truncate" title={count}>
              {count}
            </span>
            {status && (
              <span className="trace-status" data-status={status}>
                {capitalize(status)}
              </span>
            )}
          </span>
          {duration && (
            <span
              className="trace-elapsed font-medium"
              title="Elapsed time from the first execution starting"
            >
              {duration}
              <span className="sr-only"> elapsed</span>
            </span>
          )}
        </button>
        <button
          type="button"
          aria-label="Dismiss run"
          title="Dismiss run"
          onClick={() => onDismiss(run.id)}
          className="trace-dismiss rounded text-muted-foreground opacity-0 group-hover:opacity-100 focus-visible:opacity-100"
        >
          <XIcon size={13} />
        </button>
      </div>
      {isExpanded && (
        <RunTimeline
          run={run}
          state={state}
          hostTimeOriginMs={hostTimeOriginMs}
        />
      )}
    </section>
  );
}

function LiveDuration({ monotonicStartMs }: { monotonicStartMs: number }) {
  const [now, setNow] = useState(() => performance.now());
  useInterval(() => setNow(performance.now()), {
    delayMs: 100,
    whenVisible: true,
  });
  return formatElapsedTime(Math.max(0, now - monotonicStartMs));
}
