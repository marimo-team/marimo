/* Copyright 2026 Marimo. All rights reserved. */

import { type CalendarDateTime, parseDateTime } from "@internationalized/date";
import { type JSX, useId } from "react";
import { z } from "zod";
import { DatePicker } from "@/components/ui/date-picker";
import type { IPlugin, IPluginProps, Setter } from "../types";
import { Labeled } from "./common/labeled";
import { useDraftValue } from "./common/use-draft-value";

type T = string;

interface Data {
  label: string | null;
  start: string;
  stop: string;
  step?: string;
  precision: "hour" | "minute" | "second";
  fullWidth: boolean;
  disabled?: boolean;
}

export class DateTimePickerPlugin implements IPlugin<T, Data> {
  public tagName = "marimo-datetime";

  public validator = z.object({
    initialValue: z.string(),
    label: z.string().nullable(),
    start: z.string(),
    stop: z.string(),
    step: z.string().optional(),
    precision: z.enum(["hour", "minute", "second"]).default("minute"),
    fullWidth: z.boolean().default(false),
    disabled: z.boolean().optional(),
  });

  public render(props: IPluginProps<T, Data>): JSX.Element {
    return (
      <DateTimePickerComponent
        {...props.data}
        resetKey={props.resetKey}
        value={props.value}
        setValue={props.setValue}
      />
    );
  }
}

interface DateTimePickerProps extends Data {
  value: T;
  setValue: Setter<T>;
  resetKey?: number;
}

function truncate(
  value: CalendarDateTime,
  precision: Data["precision"],
): CalendarDateTime {
  switch (precision) {
    case "hour":
      return value.set({ minute: 0, second: 0 });
    case "minute":
      return value.set({ second: 0 });
    case "second":
      return value;
  }
}

const DateTimePickerComponent = (props: DateTimePickerProps): JSX.Element => {
  const labelId = useId();
  const [draft, setDraft] = useDraftValue(props.value, props.resetKey);
  const minValue = parseDateTime(props.start);
  const maxValue = parseDateTime(props.stop);
  const handleInput = (valueAsDateTime: CalendarDateTime | null) => {
    if (!valueAsDateTime) {
      return;
    }

    // React Aria keeps units finer than `precision`, which users can't see or
    // edit, so a value that looks equal to a bound may fall just outside it.
    const looksLike = (bound: CalendarDateTime) =>
      truncate(valueAsDateTime, props.precision).compare(
        truncate(bound, props.precision),
      ) === 0;
    let next = valueAsDateTime;
    if (next.compare(minValue) < 0 && looksLike(minValue)) {
      next = minValue;
    } else if (next.compare(maxValue) > 0 && looksLike(maxValue)) {
      next = maxValue;
    }

    const isoStr = next.toString();
    setDraft(isoStr);
    if (next.compare(minValue) >= 0 && next.compare(maxValue) <= 0) {
      props.setValue(isoStr);
    }
  };

  // Add null check and default to undefined when no value is provided
  const parsedValue = draft ? parseDateTime(draft) : undefined;

  return (
    <Labeled labelId={labelId} label={props.label} fullWidth={props.fullWidth}>
      <DatePicker
        granularity={props.precision}
        value={parsedValue}
        validationBehavior="aria"
        onChange={handleInput}
        aria-labelledby={props.label ? labelId : undefined}
        aria-label={props.label ? undefined : "date time picker"}
        minValue={minValue}
        maxValue={maxValue}
        isDisabled={props.disabled}
      />
    </Labeled>
  );
};
