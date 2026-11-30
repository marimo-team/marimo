/* Copyright 2026 Marimo. All rights reserved. */

import type { TopLevelSpec } from "vega-lite";
import type { TimeUnit } from "vega-lite/types_unstable/timeunit.js";
import type {
  ExecutionId,
  ExecutionStateOutput,
  ExecutionOutcomeOutput,
} from "@marimo-team/client/protocol";
import type { ResolvedTheme } from "@/theme/useTheme";

const REACT_HOVER_SIGNAL = "hoveredExecutionId";
export const VEGA_HOVER_SIGNAL = "executionHover";

export type ChartPosition = "sideBySide" | "above";
export interface ChartValues {
  executionId: ExecutionId;
  cellNum: number;
  startTimestamp: string;
  endTimestamp: string;
  status:
    | Exclude<ExecutionStateOutput["status"], "completed">
    | ExecutionOutcomeOutput["kind"];
}

const cellNumField = "cellNum" satisfies keyof ChartValues;
const executionField = "executionId" satisfies keyof ChartValues;
const startTimestampField = "startTimestamp" satisfies keyof ChartValues;
const endTimestampField = "endTimestamp" satisfies keyof ChartValues;
const statusField = "status" satisfies keyof ChartValues;

export function createGanttBaseSpec(
  chartValues: ChartValues[],
  hiddenInputElementId: string,
  chartPosition: ChartPosition,
  theme: ResolvedTheme,
): Readonly<TopLevelSpec> {
  // @ts-expect-error - Supported by vega/vega-lite but invalid "TimeUnit" option from exported type
  const timeUnit: TimeUnit = "hoursminutessecondsmilliseconds";
  return {
    $schema: "https://vega.github.io/schema/vega-lite/v6.json",
    background: theme === "dark" ? "black" : undefined,
    mark: {
      type: "bar",
      cornerRadius: 2,
    },
    params: [
      {
        name: REACT_HOVER_SIGNAL,
        bind: { element: `#${hiddenInputElementId}` },
      },
      {
        name: VEGA_HOVER_SIGNAL,
        select: {
          type: "point",
          on: "mouseover",
          fields: [executionField],
          clear: "mouseout",
        },
      },
    ],
    height: {
      step: chartPosition === "sideBySide" ? 26 : 21,
    },
    encoding: {
      y: {
        field: cellNumField,
        scale: { paddingInner: 0.2 },
        sort: { field: "sortPriority" },
        title: "cell",
        axis: chartPosition === "sideBySide" ? null : undefined,
      },
      x: {
        field: startTimestampField,
        type: "temporal",
        axis: { orient: "top", title: null },
      },
      x2: {
        field: endTimestampField,
        type: "temporal",
      },
      tooltip: [
        {
          field: startTimestampField,
          type: "temporal",
          timeUnit: timeUnit,
          title: "Start",
        },
        {
          field: endTimestampField,
          type: "temporal",
          timeUnit: timeUnit,
          title: "End",
        },
      ],
      size: {
        value: {
          expr: `${REACT_HOVER_SIGNAL} === datum.${executionField} ? 19.5 : 18`,
        },
      },
      color: {
        field: statusField,
        scale: {
          domain: [
            "succeeded",
            "failed",
            "queued",
            "running",
            "skipped",
            "cancelled",
          ],
          range: ["#37BE5F", "red", "grey", "steelblue", "grey", "darkorange"],
        },
        legend: null,
      },
    },
    data: {
      values: chartValues,
    },
    transform: [
      {
        // Sort queued cells to the bottom
        calculate: `datum.${statusField} === 'queued' ? 9999999999999 : datum.${startTimestampField}`,
        as: "sortPriority",
      },
    ],
    config: {
      view: {
        stroke: "transparent",
      },
    },
  };
}
