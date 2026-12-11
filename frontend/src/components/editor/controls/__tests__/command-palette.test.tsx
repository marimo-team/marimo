/* Copyright 2026 Marimo. All rights reserved. */

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import { expect, it, vi } from "vitest";
import { useNotebookActions } from "../../actions/useNotebookActions";
import CommandPalette from "../command-palette";

vi.mock("../../actions/useNotebookActions", () => ({
  useNotebookActions: vi.fn(),
}));
vi.mock("../../actions/useCellActionButton", () => ({
  useCellActionButtons: () => [],
}));
vi.mock("../../actions/useConfigActions", () => ({
  useConfigActions: () => [],
}));

it("builds current actions only while open and keeps the opening shortcut active", async () => {
  HTMLElement.prototype.scrollIntoView = vi.fn();
  const firstAction = vi.fn();
  const nextAction = vi.fn();
  vi.mocked(useNotebookActions).mockReturnValue([
    { label: "First action", handle: firstAction },
  ]);
  render(
    <Provider store={createStore()}>
      <CommandPalette />
    </Provider>,
  );
  expect(useNotebookActions).not.toHaveBeenCalled();

  fireEvent.keyDown(document, { key: "k", ctrlKey: true });
  await screen.findByPlaceholderText("Type to search...");
  fireEvent.click(screen.getByText("First action"));
  await waitFor(() => expect(firstAction).toHaveBeenCalledOnce());
  await waitFor(() =>
    expect(screen.queryByPlaceholderText("Type to search...")).toBeNull(),
  );

  vi.mocked(useNotebookActions)
    .mockClear()
    .mockReturnValue([{ label: "Updated action", handle: nextAction }]);
  fireEvent.keyDown(document, { key: "x" });
  expect(useNotebookActions).not.toHaveBeenCalled();

  fireEvent.keyDown(document, { key: "k", ctrlKey: true });
  await screen.findByPlaceholderText("Type to search...");
  expect(screen.queryByText("First action")).toBeNull();
  fireEvent.click(screen.getByText("Updated action"));
  await waitFor(() => expect(nextAction).toHaveBeenCalledOnce());
  expect(firstAction).toHaveBeenCalledOnce();
});

it("ignores keydown events that are already defaultPrevented", async () => {
  HTMLElement.prototype.scrollIntoView = vi.fn();
  vi.mocked(useNotebookActions).mockClear().mockReturnValue([]);
  render(
    <Provider store={createStore()}>
      <CommandPalette />
    </Provider>,
  );

  const prevented = new KeyboardEvent("keydown", {
    key: "k",
    ctrlKey: true,
    bubbles: true,
    cancelable: true,
  });
  prevented.preventDefault();
  fireEvent(document, prevented);

  expect(screen.queryByPlaceholderText("Type to search...")).toBeNull();
  expect(useNotebookActions).not.toHaveBeenCalled();

  const active = new KeyboardEvent("keydown", {
    key: "k",
    ctrlKey: true,
    bubbles: true,
    cancelable: true,
  });
  fireEvent(document, active);
  expect(active.defaultPrevented).toBe(true);
  await screen.findByPlaceholderText("Type to search...");
});

it("closes the palette when pressing Ctrl+K inside the search input", async () => {
  HTMLElement.prototype.scrollIntoView = vi.fn();
  vi.mocked(useNotebookActions)
    .mockClear()
    .mockReturnValue([
      { label: "First action", handle: vi.fn() },
      { label: "Second action", handle: vi.fn() },
    ]);
  render(
    <Provider store={createStore()}>
      <CommandPalette />
    </Provider>,
  );

  fireEvent.keyDown(document, { key: "k", ctrlKey: true });
  const searchInput = await screen.findByPlaceholderText("Type to search...");
  searchInput.focus();

  const closeEvent = new KeyboardEvent("keydown", {
    key: "k",
    ctrlKey: true,
    bubbles: true,
    cancelable: true,
  });
  fireEvent(searchInput, closeEvent);

  expect(closeEvent.defaultPrevented).toBe(true);
  await waitFor(() =>
    expect(screen.queryByPlaceholderText("Type to search...")).toBeNull(),
  );
});
