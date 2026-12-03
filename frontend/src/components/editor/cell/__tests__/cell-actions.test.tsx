/* Copyright 2026 Marimo. All rights reserved. */

import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { createRef } from "react";
import { expect, it, vi } from "vitest";
import { cellId } from "@/__tests__/branded";
import { useCellActionButtons } from "../../actions/useCellActionButton";
import {
  CellActionsDropdown,
  type CellActionsDropdownHandle,
} from "../cell-actions";

vi.mock("../../actions/useCellActionButton", () => ({
  useCellActionButtons: vi.fn(),
}));

it("builds actions only for the open cell and restores focus on dismissal", async () => {
  HTMLElement.prototype.scrollIntoView = vi.fn();
  const dropdown = createRef<CellActionsDropdownHandle>();
  const select = vi.fn(() => document.activeElement);
  vi.mocked(useCellActionButtons).mockReturnValue([
    [{ label: "Run cell", handle: select }],
  ]);
  render(
    <>
      {Array.from({ length: 20 }, (_, i) => (
        <CellActionsDropdown
          key={i}
          ref={i === 7 ? dropdown : undefined}
          cellId={cellId(String(i))}
          name=""
          config={{}}
          status="idle"
          blocked={false}
          hasOutput={false}
          hasConsoleOutput={false}
          getEditorView={() => null}
          showTooltip={false}
        >
          <button type="button">Actions {i}</button>
        </CellActionsDropdown>
      ))}
    </>,
  );
  expect(useCellActionButtons).not.toHaveBeenCalled();

  const trigger = screen.getByRole("button", { name: "Actions 7" });
  trigger.focus();
  act(() => dropdown.current?.toggle());
  const search = await screen.findByRole("combobox");
  expect(search).toHaveFocus();
  fireEvent.keyDown(search, { key: "Escape" });
  await waitFor(() => expect(trigger).toHaveFocus());
  expect(select).not.toHaveBeenCalled();

  fireEvent.click(trigger);
  fireEvent.click(await screen.findByRole("option", { name: "Run cell" }));
  await waitFor(() => expect(select).toHaveBeenCalledTimes(1));
  expect(select).toHaveReturnedWith(trigger);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(
    new Set(
      vi
        .mocked(useCellActionButtons)
        .mock.calls.map(([{ cell }]) => cell?.cellId),
    ),
  ).toEqual(new Set([cellId("7")]));
});
