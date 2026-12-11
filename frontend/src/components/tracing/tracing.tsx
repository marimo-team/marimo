/* Copyright 2026 Marimo. All rights reserved. */

import type {
  ExecutionId,
  ExecutionOutput,
} from "@marimo-team/client/protocol";
import {
  ActivityIcon,
  ChevronDown,
  ChevronRight,
  CircleCheck,
  CircleEllipsis,
  CircleMinus,
  CirclePlayIcon,
  CircleStop,
  CircleX,
  XIcon,
} from "lucide-react";
import React, { type JSX, Suspense, useEffect, useRef, useState } from "react";
import { Panel, PanelGroup, PanelResizeHandle } from "react-resizable-panels";
import { useVegaEmbed } from "react-vega";
import useResizeObserver from "use-resize-observer";
import { compile } from "vega-lite";
import { Tooltip } from "@/components/ui/tooltip";
import { useCellIds } from "@/core/cells/cells";
import type { CellId } from "@/core/cells/ids";
import { formatLogTimestamp } from "@/core/cells/logs";
import type { RetainedRun } from "./run-history-store";
import { completedAt, startedAt } from "@/core/notebook/replica";
import { MAX_PREVIEW_LENGTH, useRunHistory } from "./run-history";
import { type ResolvedTheme, useTheme } from "@/theme/useTheme";
import { cn } from "@/utils/cn";
import { formatElapsedTime } from "@/utils/time";
import { ClearButton } from "../buttons/clear-button";
import type { SignalListener } from "../charts/types";
import { ElapsedTime } from "../editor/cell/CellStatus";
import { PanelEmptyState } from "../editor/chrome/panels/empty-state";
import { usePanelSection } from "../editor/chrome/panels/panel-context";
import { CellLink } from "../editor/links/cell-link";
import {
  type ChartPosition,
  type ChartValues,
  createGanttBaseSpec,
  VEGA_HOVER_SIGNAL,
} from "./tracing-spec";
import { formatChartTime } from "./utils";

export const Tracing: React.FC = () => {
  const { runs, remove } = useRunHistory();

  const { theme } = useTheme();
  const [chartPosition, setChartPosition] = useState<ChartPosition>("above");
  const chartPositionId = React.useId();
  const panelSection = usePanelSection();

  const toggleChartPosition = () => {
    if (chartPosition === "above") {
      setChartPosition("sideBySide");
    } else {
      setChartPosition("above");
    }
  };

  if (runs.length === 0) {
    return (
      <PanelEmptyState
        title="No traces"
        description={<span>Cell executions will appear here.</span>}
        icon={<ActivityIcon />}
      />
    );
  }

  const tracingComponent = (
    <div className="py-1 px-2 overflow-y-scroll h-full">
      <div className="flex flex-row justify-start gap-3">
        <div className="flex flex-row gap-1 items-center">
          <label htmlFor={chartPositionId} className="text-xs">
            Inline chart
          </label>
          <input
            type="checkbox"
            id={chartPositionId}
            name="chartPosition"
            data-testid="chartPosition"
            onClick={toggleChartPosition}
            defaultChecked={chartPosition === "sideBySide"}
            className="h-3 cursor-pointer"
          />
        </div>

        <ClearButton
          dataTestId="clear-traces-button"
          onClick={() => remove()}
        />
      </div>

      <div className="flex flex-col gap-3">
        {runs.map((run, index) => (
          <TraceBlock
            key={run.id}
            run={run}
            isMostRecentRun={index === 0}
            chartPosition={chartPosition}
            theme={theme}
            onDismiss={() => remove(run.id)}
          />
        ))}
      </div>
    </div>
  );

  if (panelSection === "sidebar") {
    return tracingComponent;
  }

  // Allow the panel to be resized when in the wider developer panel
  return (
    <PanelGroup direction="horizontal" className="h-full">
      <Panel defaultSize={50} minSize={30} maxSize={80}>
        {tracingComponent}
      </Panel>
      <PanelResizeHandle className="w-1 bg-border hover:bg-primary/50 transition-colors" />
      <Panel defaultSize={50}>
        <div />
      </Panel>
    </PanelGroup>
  );
};

const TraceBlock: React.FC<{
  run: RetainedRun;
  isMostRecentRun: boolean;
  chartPosition: ChartPosition;
  theme: ResolvedTheme;
  onDismiss: () => void;
}> = ({ run, isMostRecentRun, chartPosition, theme, onDismiss }) => {
  const [expanded, setExpanded] = useState<boolean>();
  const isExpanded = expanded ?? isMostRecentRun;
  const Icon = isExpanded ? ChevronDown : ChevronRight;
  const chevron = <Icon height={16} className="inline" />;

  const traceTitle = (
    <button
      type="button"
      aria-expanded={isExpanded}
      className="text-sm cursor-pointer"
      onClick={() => setExpanded(!isExpanded)}
    >
      Run -{" "}
      {run.createdAt === null
        ? "Unknown time"
        : formatLogTimestamp(Date.parse(run.createdAt) / 1000)}
      {chevron}
    </button>
  );

  return (
    <div
      className={cn(
        "grid grid-cols-1",
        isExpanded &&
          chartPosition === "sideBySide" &&
          "grid-cols-[minmax(0,3fr)_minmax(0,2fr)] grid-rows-[auto_1fr]",
      )}
    >
      <div className="group flex items-center gap-1 font-mono font-semibold">
        {traceTitle}
        <button
          type="button"
          aria-label="Dismiss run"
          title="Dismiss run"
          onClick={onDismiss}
          className="rounded p-1 text-muted-foreground opacity-0 group-hover:opacity-100 focus-visible:opacity-100"
        >
          <XIcon size={12} />
        </button>
      </div>
      {isExpanded && (
        <TraceBlockBody run={run} chartPosition={chartPosition} theme={theme} />
      )}
    </div>
  );
};

const TraceBlockBody: React.FC<{
  run: RetainedRun;
  chartPosition: ChartPosition;
  theme: ResolvedTheme;
}> = ({ run, chartPosition, theme }) => {
  const [hoveredExecutionId, setHoveredExecutionId] =
    useState<ExecutionId | null>(null);
  const vegaRef = useRef<HTMLDivElement>(null);
  const { ref, width = 300 } = useResizeObserver<HTMLDivElement>();

  const cellIds = useCellIds();

  const rows = [...run.executions.values()].flatMap(({ record, source }) => {
    if (record.cell_id === null) {
      return [];
    }
    const start = startedAt(record);
    const end = completedAt(record);
    const timestamp = start ?? record.created_at ?? end;
    return [
      {
        record,
        cellId: record.cell_id,
        codePreview: source?.slice(0, MAX_PREVIEW_LENGTH) ?? "",
        timestamp: timestamp === null ? null : Date.parse(timestamp) / 1000,
        duration:
          start === null || end === null
            ? null
            : Date.parse(end) - Date.parse(start),
        status:
          record.state.status === "completed"
            ? record.state.outcome.kind
            : record.state.status,
      },
    ];
  });
  const chartValues: ChartValues[] = rows.flatMap((row) =>
    row.timestamp === null
      ? []
      : [
          {
            executionId: row.record.id,
            cellNum: cellIds.indexOf(row.cellId),
            startTimestamp: formatChartTime(row.timestamp),
            endTimestamp: formatChartTime(
              row.timestamp + (row.duration ?? 0) / 1000,
            ),
            status: row.status,
          },
        ],
  );

  const hiddenInputElementId = `hiddenInputElement-${run.id}`;
  const vegaSpec = compile(
    createGanttBaseSpec(
      chartValues,
      hiddenInputElementId,
      chartPosition,
      theme,
    ),
  ).spec;

  const embed = useVegaEmbed({
    ref: vegaRef,
    spec: vegaSpec,
    options: {
      theme: theme === "dark" ? "dark" : undefined,
      width: width - 50,
      height: chartPosition === "above" ? 120 : 100,
      actions: false,
      // Using vega instead of vegaLite as some parts of the spec get interpreted as vega & will throw warnings
      mode: "vega",
      renderer: "canvas",
    },
  });

  useEffect(() => {
    const signalListeners: SignalListener[] = [
      {
        signalName: VEGA_HOVER_SIGNAL,
        handler: (_name: string, value: unknown) => {
          const id =
            value &&
            typeof value === "object" &&
            "executionId" in value &&
            Array.isArray(value.executionId)
              ? value.executionId[0]
              : null;
          setHoveredExecutionId(typeof id === "string" ? id : null);
        },
      },
    ];

    signalListeners.forEach(({ signalName, handler }) => {
      embed?.view.addSignalListener(signalName, handler);
    });

    return () => {
      signalListeners.forEach(({ signalName, handler }) => {
        embed?.view.removeSignalListener(signalName, handler);
      });
    };
  }, [embed]);

  const traceRows = (
    <div className="min-w-0 font-mono">
      <TraceRows
        run={run}
        rows={rows}
        hoveredExecutionId={hoveredExecutionId}
        hiddenInputElementId={hiddenInputElementId}
      />
    </div>
  );

  const chartElement = (
    <div
      className={
        chartPosition === "sideBySide"
          ? "-mt-0.5 col-start-2 row-start-1 row-span-2 min-w-0"
          : "min-w-0"
      }
      ref={ref}
    >
      <Suspense>
        <div ref={vegaRef} />
      </Suspense>
    </div>
  );

  if (chartPosition === "above") {
    return (
      <>
        {chartElement}
        {traceRows}
      </>
    );
  }

  return (
    <>
      {traceRows}
      {chartElement}
    </>
  );
};

interface TraceRowData {
  record: ExecutionOutput;
  cellId: CellId;
  codePreview: string;
  timestamp: number | null;
  duration: number | null;
  status: ChartValues["status"];
}

const TraceRows = (props: {
  rows: TraceRowData[];
  run: RetainedRun;
  hoveredExecutionId: ExecutionId | null;
  hiddenInputElementId: string;
}) => {
  const { run, rows, hoveredExecutionId, hiddenInputElementId } = props;

  // To send signals to Vega from React, we bind a hidden input element
  const hiddenInputRef = useRef<HTMLInputElement>(null);
  const dispatchHoverEvent = (executionId: ExecutionId | null) => {
    // dispatch input event to trigger vega's param to update
    if (hiddenInputRef.current) {
      hiddenInputRef.current.value = executionId ?? "";
      hiddenInputRef.current.dispatchEvent(
        new Event("input", { bubbles: true }),
      );
    }
  };

  return (
    <div className="mt-0.5 ml-3 grid grid-cols-[max-content_fit-content(40%)_minmax(0,1fr)_max-content] gap-x-2 gap-y-0.5 text-xs">
      <input
        type="text"
        id={hiddenInputElementId}
        defaultValue=""
        hidden={true}
        ref={hiddenInputRef}
      />
      {rows.map((row) => (
        <TraceRow
          key={row.record.id}
          row={row}
          causeCellId={
            row.record.caused_by_id === null
              ? undefined
              : run.executions.get(row.record.caused_by_id)?.record.cell_id
          }
          hovered={row.record.id === hoveredExecutionId}
          dispatchHoverEvent={dispatchHoverEvent}
        />
      ))}
    </div>
  );
};

const StatusIcons: Record<ChartValues["status"], JSX.Element> = {
  succeeded: <CircleCheck color="green" size={14} />,
  running: <CirclePlayIcon color="var(--blue-10)" size={14} />,
  failed: <CircleX color="red" size={14} />,
  skipped: <CircleMinus color="grey" size={14} />,
  cancelled: <CircleStop color="var(--amber-10)" size={14} />,
  queued: <CircleEllipsis color="grey" size={14} />,
};

interface TraceRowProps {
  row: TraceRowData;
  causeCellId: CellId | null | undefined;
  hovered: boolean;
  dispatchHoverEvent: (executionId: ExecutionId | null) => void;
}

const ExecutionCause = ({
  id,
  cellId,
}: {
  id: ExecutionId;
  cellId: CellId | null | undefined;
}) => {
  let label: React.ReactNode = `execution ${id}`;
  if (cellId === null) {
    label = "scratch code";
  } else if (cellId !== undefined) {
    label = <CellLink cellId={cellId} />;
  }
  return (
    <span
      className="col-start-2 col-end-[-1] truncate text-muted-foreground"
      title={`Caused by execution ${id}`}
    >
      Caused by {label}
    </span>
  );
};

const TraceRow: React.FC<TraceRowProps> = ({
  row,
  causeCellId,
  hovered,
  dispatchHoverEvent,
}: TraceRowProps) => {
  const elapsedTimeStr = formatElapsedTime(row.duration) || "–";

  const elapsedTimeTooltip =
    row.duration !== null ? (
      <span>
        This cell took <ElapsedTime elapsedTime={elapsedTimeStr} /> to run
      </span>
    ) : (
      <span>Duration unavailable</span>
    );

  const handleMouseEnter = () => {
    dispatchHoverEvent(row.record.id);
  };

  const handleMouseLeave = () => {
    dispatchHoverEvent(null);
  };

  return (
    <div
      className={cn(
        "col-span-full grid grid-cols-subgrid items-center px-1 py-1 hover:bg-(--gray-3)",
        hovered && "bg-(--gray-3)",
      )}
      onMouseEnter={handleMouseEnter}
      onMouseLeave={handleMouseLeave}
    >
      <span
        className="whitespace-nowrap text-muted-foreground tabular-nums"
        title={`Execution ${row.record.id}`}
      >
        {row.timestamp === null ? "–" : formatLogTimestamp(row.timestamp)}
      </span>
      <CellLink
        cellId={row.cellId}
        className="min-w-0 max-w-full justify-self-start truncate font-semibold"
      />
      <span className="truncate text-muted-foreground" title={row.codePreview}>
        {row.codePreview}
      </span>

      <div className="flex items-center justify-end gap-1 whitespace-nowrap tabular-nums">
        <Tooltip content={elapsedTimeTooltip}>
          <span className="text-muted-foreground">{elapsedTimeStr}</span>
        </Tooltip>

        <Tooltip content={row.status}>{StatusIcons[row.status]}</Tooltip>
      </div>
      {row.record.caused_by_id !== null && (
        <ExecutionCause id={row.record.caused_by_id} cellId={causeCellId} />
      )}
    </div>
  );
};
