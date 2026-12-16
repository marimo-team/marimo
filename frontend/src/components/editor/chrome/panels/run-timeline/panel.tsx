/* Copyright 2026 Marimo. All rights reserved. */

import { ActivityIcon } from "lucide-react";
import { ClearButton } from "@/components/buttons/clear-button";
import { PanelEmptyState } from "../empty-state";
import { useRunHistory } from "@/components/tracing/run-history";
import { RunSection } from "./run-section";
import "./panel.css";

/** Browse and dismiss the run history collected by the editor session. */
export default function RunTimelinePanel() {
  const { runs, dismissRuns } = useRunHistory();

  if (runs.length === 0) {
    return (
      <PanelEmptyState
        title="No runs yet"
        description="Cell executions will appear here."
        icon={<ActivityIcon />}
      />
    );
  }

  return (
    <div className="trace-panel h-full overflow-auto">
      <div className="trace-history min-h-full max-w-6xl content-start border-r border-border px-3 py-2">
        <div className="col-span-full flex items-center justify-between border-b pb-1.5 text-xs text-muted-foreground">
          <span>
            {runs.length} {runs.length === 1 ? "run" : "runs"}
          </span>
          <ClearButton
            dataTestId="clear-traces-button"
            onClick={() => dismissRuns()}
          />
        </div>
        {runs.map((run, index) => (
          <RunSection
            key={run.id}
            run={run}
            isNewest={index === 0}
            onDismiss={dismissRuns}
          />
        ))}
      </div>
    </div>
  );
}
