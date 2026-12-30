/* Copyright 2026 Marimo. All rights reserved. */

import { type CalendarDate, parseDate } from "@internationalized/date";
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
  fullWidth: boolean;
  disabled?: boolean;
}

export class DatePickerPlugin implements IPlugin<T, Data> {
  public tagName = "marimo-date";

  public validator = z.object({
    initialValue: z.string(),
    label: z.string().nullable(),
    start: z.string(),
    stop: z.string(),
    step: z.string().optional(),
    fullWidth: z.boolean().default(false),
    disabled: z.boolean().optional(),
  });

  public render(props: IPluginProps<T, Data>): JSX.Element {
    return (
      <DatePickerComponent
        {...props.data}
        resetKey={props.resetKey}
        value={props.value}
        setValue={props.setValue}
        disabled={props.data.disabled}
      />
    );
  }
}

interface DatePickerProps extends Data {
  value: T;
  setValue: Setter<T>;
  resetKey?: number;
}

const DatePickerComponent = (props: DatePickerProps): JSX.Element => {
  const labelId = useId();
  const [draft, setDraft] = useDraftValue(props.value, props.resetKey);
  const minValue = parseDate(props.start);
  const maxValue = parseDate(props.stop);
  const handleInput = (valueAsDate: CalendarDate | null) => {
    if (!valueAsDate) {
      return;
    }

    const isoStr = valueAsDate.toString();
    setDraft(isoStr);
    if (
      valueAsDate.compare(minValue) >= 0 &&
      valueAsDate.compare(maxValue) <= 0
    ) {
      props.setValue(isoStr);
    }
  };

  return (
    <Labeled labelId={labelId} label={props.label} fullWidth={props.fullWidth}>
      <DatePicker
        granularity="day"
        value={parseDate(draft)}
        validationBehavior="aria"
        onChange={handleInput}
        aria-labelledby={props.label ? labelId : undefined}
        aria-label={props.label ? undefined : "date picker"}
        minValue={minValue}
        maxValue={maxValue}
        isDisabled={props.disabled}
      />
    </Labeled>
  );
};
