/* Copyright 2026 Marimo. All rights reserved. */

import { type CalendarDate, parseDate } from "@internationalized/date";
import { type JSX, useId } from "react";
import { z } from "zod";
import { DateRangePicker } from "@/components/ui/date-picker";
import type { IPlugin, IPluginProps, Setter } from "../types";
import { Labeled } from "./common/labeled";
import { useDraftValue } from "./common/use-draft-value";

type T = [string, string];

interface Data {
  label: string | null;
  start: string;
  stop: string;
  step?: string;
  fullWidth: boolean;
  disabled?: boolean;
}

export class DateRangePickerPlugin implements IPlugin<T, Data> {
  public tagName = "marimo-date-range";

  public validator = z.object({
    initialValue: z.tuple([z.string(), z.string()]),
    label: z.string().nullable(),
    start: z.string(),
    stop: z.string(),
    step: z.string().optional(),
    fullWidth: z.boolean().default(false),
    disabled: z.boolean().optional(),
  });

  public render(props: IPluginProps<T, Data>): JSX.Element {
    return (
      <DateRangePickerComponent
        {...props.data}
        resetKey={props.resetKey}
        value={props.value}
        setValue={props.setValue}
      />
    );
  }
}

interface DateRangePickerProps extends Data {
  value: T;
  setValue: Setter<T>;
  resetKey?: number;
}

const DateRangePickerComponent = (props: DateRangePickerProps): JSX.Element => {
  const labelId = useId();
  const [draft, setDraft] = useDraftValue(props.value, props.resetKey);
  const minValue = parseDate(props.start);
  const maxValue = parseDate(props.stop);
  const handleInput = (
    valueAsDateRange: {
      start: CalendarDate;
      end: CalendarDate;
    } | null,
  ) => {
    if (!valueAsDateRange) {
      return;
    }

    const { start, end } = valueAsDateRange;
    const isoStrRange: T = [start.toString(), end.toString()];
    setDraft(isoStrRange);
    if (
      start.compare(minValue) >= 0 &&
      end.compare(maxValue) <= 0 &&
      start.compare(end) <= 0
    ) {
      props.setValue(isoStrRange);
    }
  };

  return (
    <Labeled labelId={labelId} label={props.label} fullWidth={props.fullWidth}>
      <DateRangePicker
        granularity="day"
        value={{
          start: parseDate(draft[0]),
          end: parseDate(draft[1]),
        }}
        validationBehavior="aria"
        onChange={handleInput}
        aria-labelledby={props.label ? labelId : undefined}
        aria-label={props.label ? undefined : "date range picker"}
        minValue={minValue}
        maxValue={maxValue}
        isDisabled={props.disabled}
      />
    </Labeled>
  );
};
