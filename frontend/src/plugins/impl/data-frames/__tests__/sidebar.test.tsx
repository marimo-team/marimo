/* Copyright 2026 Marimo. All rights reserved. */

import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { useState } from "react";
import { expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { Sidebar, TransformPanel } from "../panel";
import { type TransformType, TransformTypeSchema } from "../schema";
import type { ColumnId } from "../types";

const transform: TransformType = { type: "select_columns", column_ids: [] };

function filterProps(operator: string, value: unknown) {
  return {
    columns: new Map([["amount" as ColumnId, "decimal"]]),
    initialValue: {
      transforms: [
        TransformTypeSchema.parse({
          type: "filter_rows",
          where: [{ column_id: "amount", operator, value }],
        }),
      ],
    },
    onChange: vi.fn(),
    onInvalidChange: vi.fn(),
    lazy: false,
    getColumnValues: vi.fn(async () => ({
      values: [] as unknown[],
      too_many_values: false,
    })),
  };
}

it("clears stale numbers and validates text when decimal metadata arrives", async () => {
  const props = filterProps("==", 1);
  props.columns.set("amount" as ColumnId, "number");
  const { onChange, onInvalidChange } = props;
  const { rerender } = render(
    <TooltipProvider>
      <TransformPanel {...props} />
    </TooltipProvider>,
  );
  rerender(
    <TooltipProvider>
      <TransformPanel
        {...props}
        columnTypesPerStep={[
          [["amount", ["number", "Decimal(precision=18, scale=17)"]]],
        ]}
      />
    </TooltipProvider>,
  );
  const input = screen.getByRole("textbox");
  expect(input).toHaveValue("");
  for (const value of ["1.12345678901234567", "1e400"]) {
    fireEvent.change(input, { target: { value } });
    await waitFor(() =>
      expect(onChange.mock.lastCall?.[0]).toMatchObject({
        transforms: [
          { where: [{ column_id: "amount", operator: "==", value }] },
        ],
      }),
    );
  }
  for (const invalid of ["abc", ""]) {
    onChange.mockClear();
    onInvalidChange.mockClear();
    fireEvent.change(input, { target: { value: invalid } });
    await waitFor(() => expect(onInvalidChange).toHaveBeenCalled());
    expect(onChange).not.toHaveBeenCalled();
  }
});

it("shows validation errors on each invalid decimal bound", async () => {
  const props = filterProps("between", { min: "bad", max: "1.20" });
  render(
    <TooltipProvider>
      <TransformPanel {...props} lazy={true} />
    </TooltipProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: "Apply" }));
  expect(await screen.findByText("Enter a decimal number.")).toBeVisible();
  expect(screen.getByDisplayValue("bad")).toHaveAttribute(
    "aria-invalid",
    "true",
  );
  const max = screen.getByDisplayValue("1.20");
  expect(max).toHaveAttribute("aria-invalid", "false");
  fireEvent.change(max, { target: { value: "1e" } });
  await waitFor(() =>
    expect(screen.getAllByText("Enter a decimal number.")).toHaveLength(2),
  );
  expect(props.onChange).not.toHaveBeenCalled();
});

it("accepts null in a lazy decimal filter without fetching choices", async () => {
  const props = filterProps("not_in", [null]);
  render(
    <TooltipProvider>
      <TransformPanel {...props} lazy={true} />
    </TooltipProvider>,
  );
  const input = await screen.findByRole("textbox");
  expect(input).toHaveValue("null");
  fireEvent.change(input, { target: { value: "null\nbad" } });
  fireEvent.click(screen.getByRole("button", { name: "Apply" }));
  expect(await screen.findByText("Enter a decimal number.")).toBeVisible();
  expect(props.onChange).not.toHaveBeenCalled();
  fireEvent.change(input, { target: { value: "null\n1.20" } });
  fireEvent.click(screen.getByRole("button", { name: "Apply" }));
  await waitFor(() =>
    expect(props.onChange.mock.lastCall?.[0]).toMatchObject({
      transforms: [{ where: [{ value: [null, "1.20"] }] }],
    }),
  );
  expect(props.getColumnValues).not.toHaveBeenCalled();
});

it("keeps null and exact decimal choices and rejects an empty selection", async () => {
  const text = "1.12345678901234567";
  const props = filterProps("in", [text]);
  const { onChange, onInvalidChange, getColumnValues } = props;
  getColumnValues.mockResolvedValue({
    values: [text, null],
    too_many_values: false,
  });
  render(
    <TooltipProvider>
      <TransformPanel {...props} />
    </TooltipProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: text }));
  fireEvent.click(await screen.findByRole("option", { name: "null" }));
  await waitFor(() =>
    expect(onChange.mock.lastCall?.[0]).toMatchObject({
      transforms: [{ where: [{ value: [text, null] }] }],
    }),
  );
  fireEvent.click(screen.getByRole("option", { name: text }));
  await waitFor(() =>
    expect(onChange.mock.lastCall?.[0]).toMatchObject({
      transforms: [{ where: [{ value: [null] }] }],
    }),
  );
  onChange.mockClear();
  fireEvent.click(screen.getByRole("option", { name: "null" }));
  await waitFor(() => expect(onInvalidChange).toHaveBeenCalled());
  expect(onChange).not.toHaveBeenCalled();
});

it("selects and deletes transforms through independent buttons", () => {
  const onSelect = vi.fn();
  const onDelete = vi.fn();
  render(
    <Sidebar
      items={[{ id: "first", transform }]}
      selected={0}
      onSelect={onSelect}
      onDelete={onDelete}
      onAdd={vi.fn()}
    />,
  );
  const select = screen.getByRole("button", { name: "Select Columns" });
  expect(select).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(select);
  expect(onSelect).toHaveBeenCalledExactlyOnceWith(0);
  const remove = screen.getByRole("button", {
    name: "Delete Select Columns transform 1",
  });
  remove.focus();
  expect(remove).toHaveFocus();
  fireEvent.click(remove);
  expect(onDelete).toHaveBeenCalledExactlyOnceWith(0);
  expect(onSelect).toHaveBeenCalledOnce();
});

it("preserves focused rows across value edits and removal of earlier duplicates", () => {
  const first = { id: "first", transform };
  const second = { id: "second", transform };
  const props = {
    selected: 1,
    onSelect: vi.fn(),
    onDelete: vi.fn(),
    onAdd: vi.fn(),
  };
  const { rerender } = render(<Sidebar {...props} items={[first, second]} />);
  const focused = screen.getAllByRole("button", { name: "Select Columns" })[1];
  act(() => focused.focus());
  const edited = {
    ...second,
    transform: TransformTypeSchema.parse({
      ...transform,
      column_ids: ["name"],
    }),
  };
  rerender(<Sidebar {...props} items={[first, edited]} />);
  expect(screen.getAllByRole("button", { name: "Select Columns" })[1]).toBe(
    focused,
  );
  expect(focused).toHaveFocus();

  rerender(<Sidebar {...props} items={[edited]} selected={0} />);
  expect(screen.getByRole("button", { name: "Select Columns" })).toBe(focused);
  expect(focused).toHaveFocus();
  fireEvent.click(focused);
  expect(props.onSelect).toHaveBeenLastCalledWith(0);
});

it.each([
  { count: 3, removed: 0, destination: 1 },
  { count: 3, removed: 1, destination: 0 },
  { count: 3, removed: 2, destination: 1 },
  { count: 1, removed: 0, destination: undefined },
])(
  "moves focus after deleting row $removed of $count",
  ({ count, removed, destination }) => {
    function Example() {
      const [items, setItems] = useState(
        Array.from({ length: count }, (_, index) => ({
          id: `transform-${index}`,
          transform,
        })),
      );
      return (
        <Sidebar
          items={items}
          selected={undefined}
          onSelect={vi.fn()}
          onDelete={(index) =>
            setItems((current) => current.filter((_, i) => i !== index))
          }
          onAdd={vi.fn()}
        />
      );
    }
    render(<Example />);
    const selectButtons = screen.getAllByRole("button", {
      name: "Select Columns",
    });
    const target =
      destination === undefined
        ? screen.getByRole("button", { name: "Add" })
        : selectButtons[destination];
    const remove = screen.getByRole("button", {
      name: `Delete Select Columns transform ${removed + 1}`,
    });
    act(() => remove.focus());
    fireEvent.click(remove, { detail: 0 });
    expect(remove).not.toBeInTheDocument();
    expect(target).toHaveFocus();
  },
);

it("uses persistent field-array IDs in the transformation panel", () => {
  render(
    <TooltipProvider>
      <TransformPanel
        initialValue={{ transforms: [transform, transform] }}
        columns={new Map()}
        lazy={true}
        onChange={vi.fn()}
        onInvalidChange={vi.fn()}
        getColumnValues={async () => ({ values: [], too_many_values: false })}
      />
    </TooltipProvider>,
  );
  const survivor = screen.getAllByRole("button", { name: "Select Columns" })[1];
  const remove = screen.getByRole("button", {
    name: "Delete Select Columns transform 1",
  });
  act(() => remove.focus());
  fireEvent.click(remove, { detail: 0 });
  expect(screen.getByRole("button", { name: "Select Columns" })).toBe(survivor);
  expect(survivor).toHaveFocus();
  expect(survivor).toHaveAttribute("aria-pressed", "true");
});

it("does not move focus when deletion starts outside the focused row", () => {
  render(
    <>
      <input aria-label="Transform setting" />
      <Sidebar
        items={[{ id: "first", transform }]}
        selected={0}
        onSelect={vi.fn()}
        onDelete={vi.fn()}
        onAdd={vi.fn()}
      />
    </>,
  );
  const input = screen.getByRole("textbox", { name: "Transform setting" });
  act(() => input.focus());
  fireEvent.click(
    screen.getByRole("button", {
      name: "Delete Select Columns transform 1",
    }),
  );
  expect(input).toHaveFocus();
});
