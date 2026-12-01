/* Copyright 2026 Marimo. All rights reserved. */

import type { RunId, RunStateOutput } from "@marimo-team/client/protocol";
import { ChevronDown, ChevronRight, XIcon } from "lucide-react";
import { useMemo, useState } from "react";
import type { RetainedRun } from "@/core/notebook/replica";
import { useInterval } from "@/hooks/useInterval";
import { capitalize } from "@/utils/strings";
import { formatElapsedTime } from "@/utils/time";
import { RunTimeline } from "./run-timeline";
import { timestampMs, useHostNow } from "./timeline/clock";
import { useRunState } from "./use-run-trace";

function executionCount(
  executions: RetainedRun["executions"],
  running: boolean,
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
  return running && finished < total
    ? `${finished} of ${total} finished`
    : `${total} ${total === 1 ? "execution" : "executions"}`;
}

export function RunSection({
  run,
  isNewest,
  onDismiss,
}: {
  run: RetainedRun;
  isNewest: boolean;
  onDismiss: (id: RunId) => void;
}) {
  const [userExpanded, setUserExpanded] = useState<boolean>();
  const isExpanded = userExpanded ?? isNewest;
  const Chevron = isExpanded ? ChevronDown : ChevronRight;
  const state = useRunState(run);
  const status =
    state?.status === "completed" ? state.outcome.kind : state?.status;
  const count = useMemo(
    () => executionCount(run.executions, status === "running"),
    [run.executions, status],
  );
  const shortId = run.id.replace(/^run-(?=.)/, "").slice(0, 8);
  const timestamp =
    state && state.status !== "queued" ? state.started_at : null;
  const time = timestamp ?? run.createdAt;
  const details = time
    ? `Run ID ${run.id}\n${timestamp ? "Started" : "Created"} ${new Date(time).toLocaleString()}`
    : `Run ID ${run.id}`;
  return (
    <section className="trace-run border-b py-1 last:border-0">
      <div className="trace-run-header group">
        <button
          type="button"
          aria-expanded={isExpanded}
          title={details}
          onClick={() => setUserExpanded(!isExpanded)}
          className="trace-run-toggle rounded py-1 text-start"
        >
          <Chevron size={12} className="trace-node" aria-hidden="true" />
          <span className="trace-run-summary">
            <span className="sr-only">Run </span>
            <code className="truncate font-mono font-medium">{shortId}</code>
            <span className="trace-run-count">{count}</span>
          </span>
          {status && (
            <span className="trace-status" data-status={status}>
              {capitalize(status)}
            </span>
          )}
          {state && <RunDuration state={state} />}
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
      {isExpanded && <RunTimeline run={run} state={state} />}
    </section>
  );
}

function RunDuration({ state }: { state: RunStateOutput }) {
  if (state.status === "queued" || state.started_at === null) {
    return null;
  }
  const start = timestampMs(state.started_at);
  return (
    <span
      className="trace-elapsed font-medium"
      title="Elapsed time from the first execution starting"
    >
      {state.status === "running" ? (
        <LiveDuration start={start} />
      ) : (
        formatElapsedTime(Math.max(0, timestampMs(state.completed_at) - start))
      )}
      <span className="sr-only"> elapsed</span>
    </span>
  );
}

function LiveDuration({ start }: { start: number }) {
  const hostNow = useHostNow();
  const [now, setNow] = useState(hostNow);
  useInterval(() => setNow(hostNow()), { delayMs: 100, whenVisible: true });
  return formatElapsedTime(Math.max(0, now - start));
}
