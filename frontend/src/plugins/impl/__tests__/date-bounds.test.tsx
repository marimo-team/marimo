/* Copyright 2026 Marimo. All rights reserved. */

import { act, createEvent, fireEvent, render } from "@testing-library/react";
import { createRef } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { MarimoValueInputEvent } from "@/core/dom/events";
import { initialModeAtom } from "@/core/mode";
import { store } from "@/core/state/jotai";
import {
  PluginSlot,
  type PluginSlotHandle,
} from "../../core/registerReactComponent";
import type { IPlugin } from "../../types";
import { DatePickerPlugin } from "../DatePickerPlugin";
import { DateRangePickerPlugin } from "../DateRangePlugin";
import { DateTimePickerPlugin } from "../DateTimePickerPlugin";

const BOUNDS = {
  label: null,
  fullWidth: false,
  start: "2024-02-01",
  stop: "2024-03-31",
};

function renderPlugin<T, D extends object>(
  plugin: IPlugin<T, D>,
  initial: T,
  data: D,
) {
  const host = document.createElement("div");
  for (const [key, value] of Object.entries({
    ...data,
    initialValue: initial,
  })) {
    host.dataset[key] = JSON.stringify(value);
  }
  const sent: unknown[] = [];
  host.addEventListener(MarimoValueInputEvent.TYPE, (e) => {
    sent.push((e as CustomEvent<{ value: unknown }>).detail.value);
  });

  const handle = createRef<PluginSlotHandle>();
  const view = render(
    <PluginSlot
      hostElement={host}
      plugin={plugin}
      ref={handle}
      getInitialValue={() => initial}
    />,
  );
  return {
    ...view,
    sent,
    reset: () => act(() => handle.current?.reset()),
    segments: (type: string) =>
      view.container.querySelectorAll<HTMLElement>(`[data-type="${type}"]`),
  };
}

function press(segment: HTMLElement, key: "ArrowUp" | "ArrowDown") {
  segment.focus();
  fireEvent.keyDown(segment, { key });
  fireEvent.keyUp(segment, { key });
}

function type(segment: HTMLElement, text: string) {
  segment.focus();
  for (const data of text) {
    fireEvent(
      segment,
      createEvent(
        "beforeinput",
        segment,
        { data, inputType: "insertText", bubbles: true, cancelable: true },
        { EventType: "InputEvent" },
      ),
    );
  }
}

describe("date widget bounds", () => {
  beforeEach(() => {
    store.set(initialModeAtom, "edit");
  });

  it("shows an error for a date after stop until it is back in range", () => {
    const { sent, segments, queryByText } = renderPlugin(
      new DatePickerPlugin(),
      "2024-03-15",
      BOUNDS,
    );
    const [month] = segments("month");

    press(month, "ArrowUp");
    expect(month.textContent).toBe("4");
    expect(queryByText("Value must be 3/31/2024 or earlier.")).not.toBeNull();
    expect(sent).toEqual([]);

    press(month, "ArrowDown");
    expect(queryByText(/Value must be/)).toBeNull();
    press(month, "ArrowDown");
    expect(sent).toEqual(["2024-02-15"]);
  });

  it("does not send a date before start", () => {
    const { sent, segments, queryByText } = renderPlugin(
      new DatePickerPlugin(),
      "2024-02-15",
      BOUNDS,
    );

    press(segments("month")[0], "ArrowDown");
    expect(queryByText("Value must be 2/1/2024 or later.")).not.toBeNull();
    expect(sent).toEqual([]);
  });

  it("accepts dates equal to start and stop", () => {
    const { sent, segments } = renderPlugin(
      new DatePickerPlugin(),
      "2024-02-02",
      { ...BOUNDS, stop: "2024-02-03" },
    );
    const [day] = segments("day");

    press(day, "ArrowDown");
    press(day, "ArrowUp");
    press(day, "ArrowUp");
    expect(sent).toEqual(["2024-02-01", "2024-02-02", "2024-02-03"]);
  });

  it("sends only the finished year when typed digit by digit", () => {
    const { sent, segments } = renderPlugin(
      new DatePickerPlugin(),
      "2024-03-15",
      { ...BOUNDS, start: "2020-01-01", stop: "2026-12-31" },
    );

    type(segments("year")[0], "2025");
    expect(sent).toEqual(["2025-03-15"]);
  });

  it("does not send a datetime after stop", () => {
    const { sent, segments, queryByText } = renderPlugin(
      new DateTimePickerPlugin(),
      "2024-03-31T12:00:00",
      {
        ...BOUNDS,
        start: "2024-02-01T00:00:00",
        stop: "2024-03-31T12:30:00",
        precision: "minute" as const,
      },
    );
    const [hour] = segments("hour");

    press(hour, "ArrowUp");
    expect(queryByText(/Value must be .* or earlier\./)).not.toBeNull();
    expect(sent).toEqual([]);
  });

  it.each([
    {
      precision: "minute",
      initial: "2024-03-15T16:45:42",
      stop: "2024-03-15T17:45:10",
    },
    {
      precision: "hour",
      initial: "2024-03-15T16:30:00",
      stop: "2024-03-15T17:00:00",
    },
  ] as const)(
    "sends stop when a datetime matches it to the $precision",
    ({ precision, initial, stop }) => {
      const { sent, segments, queryByText } = renderPlugin(
        new DateTimePickerPlugin(),
        initial as string,
        { ...BOUNDS, start: "2024-03-15T08:00:00", stop, precision },
      );

      press(segments("hour")[0], "ArrowUp");
      expect(queryByText(/Value must be/)).toBeNull();
      expect(sent).toEqual([stop]);
    },
  );

  it.each([
    { name: "end after stop", index: 1, key: "ArrowUp" },
    { name: "start before the minimum", index: 0, key: "ArrowDown" },
  ] as const)("does not send a range with $name", ({ index, key }) => {
    const { sent, segments, queryByText } = renderPlugin(
      new DateRangePickerPlugin(),
      ["2024-02-10", "2024-03-15"] as [string, string],
      BOUNDS,
    );

    press(segments("month")[index], key);
    expect(queryByText(/Value must be/)).not.toBeNull();
    expect(sent).toEqual([]);
  });

  it("does not send a range whose start is after its end", () => {
    const { sent, segments, queryByText } = renderPlugin(
      new DateRangePickerPlugin(),
      ["2024-02-20", "2024-03-15"] as [string, string],
      BOUNDS,
    );

    press(segments("month")[0], "ArrowUp");
    expect(queryByText("Start date must be before end date.")).not.toBeNull();
    expect(sent).toEqual([]);
  });

  it.each([
    { plugin: new DatePickerPlugin(), initial: "2024-03-15", data: BOUNDS },
    {
      plugin: new DateTimePickerPlugin(),
      initial: "2024-03-15T12:00:00",
      data: {
        ...BOUNDS,
        start: "2024-02-01T00:00:00",
        stop: "2024-03-31T00:00:00",
        precision: "minute",
      },
    },
    {
      plugin: new DateRangePickerPlugin(),
      initial: ["2024-02-10", "2024-03-15"],
      data: BOUNDS,
    },
  ])(
    "discards an out-of-range date on reset ($plugin.tagName)",
    ({ plugin, initial, data }) => {
      const { reset, segments, queryByText } = renderPlugin(
        plugin as IPlugin<unknown, object>,
        initial,
        data,
      );
      const month = [...segments("month")].at(-1)!;

      press(month, "ArrowUp");
      expect(month.textContent).toBe("4");

      reset();
      expect(month.textContent).toBe("3");
      expect(queryByText(/Value must be/)).toBeNull();
      // Re-running a cell also resets its elements, possibly mid-edit
      expect(document.activeElement).toBe(month);
    },
  );
});
