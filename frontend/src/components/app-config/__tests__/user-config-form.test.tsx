/* Copyright 2026 Marimo. All rights reserved. */

import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { createStore, Provider } from "jotai";
import { expect, it, vi } from "vitest";
import {
  configurationRecord,
  seedConfiguration,
} from "@/__mocks__/configuration";
import { TooltipProvider } from "@/components/ui/tooltip";
import { MockRequestClient } from "@/__mocks__/requests";
import { resolvedMarimoConfigAtom } from "@/core/config/config";
import { defaultUserConfig } from "@/core/config/config-schema";
import { viewStateAtom } from "@/core/mode";
import { requestClientAtom } from "@/core/network/requests";
import {
  activeUserConfigCategoryAtom,
  UserConfigForm,
} from "../user-config-form";

vi.mock("@uidotdev/usehooks", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@uidotdev/usehooks")>()),
  useMediaQuery: () => true,
}));

function setup(home = false) {
  const store = createStore();
  const client = MockRequestClient.create();
  store.set(requestClientAtom, client);
  store.set(activeUserConfigCategoryAtom, "display");
  if (home) {
    store.set(viewStateAtom, { mode: "home", cellAnchor: null });
  }
  const replica = home ? null : seedConfiguration(store);
  render(
    <Provider store={store}>
      <TooltipProvider>
        <UserConfigForm />
      </TooltipProvider>
    </Provider>,
  );
  return { store, client, replica };
}

it("keeps file-browser configuration readable and disables editing", () => {
  const { client } = setup(true);
  expect(
    screen.getByText("Open a notebook to edit configuration."),
  ).toBeInTheDocument();
  expect(screen.getByTestId("theme-select")).toBeDisabled();
  expect(screen.getByRole("tab", { name: "Editor" })).toBeEnabled();
  expect(client.saveUserConfig).not.toHaveBeenCalled();
});

it("shows backend validation errors, retains the draft, and clears the error after a valid save", async () => {
  const { client, store } = setup();
  const original = store.get(resolvedMarimoConfigAtom);
  client.saveUserConfig.mockRejectedValueOnce(
    new Error("display.theme: Invalid theme"),
  );
  fireEvent.change(screen.getByTestId("theme-select"), {
    target: { value: "dark" },
  });
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "display.theme: Invalid theme",
  );
  expect(screen.getByTestId("theme-select")).toHaveValue("dark");
  expect(store.get(resolvedMarimoConfigAtom)).toBe(original);
  fireEvent.change(screen.getByTestId("theme-select"), {
    target: { value: "system" },
  });
  await waitFor(() => expect(client.saveUserConfig).toHaveBeenCalledTimes(2));
  await waitFor(() =>
    expect(screen.queryByRole("alert")).not.toBeInTheDocument(),
  );
  expect(store.get(resolvedMarimoConfigAtom)).toBe(original);
});

it("updates untouched fields from backend events and keeps unsaved drafts", async () => {
  const { store, replica, client } = setup();
  if (!replica) {
    throw new Error("Expected notebook");
  }
  client.saveUserConfig.mockRejectedValue(new Error("Could not save"));
  fireEvent.change(screen.getByTestId("theme-select"), {
    target: { value: "dark" },
  });
  await screen.findByRole("alert");
  const next = defaultUserConfig();
  next.display.theme = "light";
  next.display.default_width = "full";
  act(() => store.set(replica.configurationAtom, configurationRecord(next)));
  expect(screen.getByTestId("theme-select")).toHaveValue("dark");
  expect(screen.getByTestId("user-config-width-select")).toHaveValue("full");
});

it("uses backend provenance for overridden indicators", () => {
  const store = createStore();
  const replica = seedConfiguration(store);
  const record = configurationRecord();
  record.provenance = [{ path: ["display", "theme"], source_id: "env_var" }];
  record.sources.push({
    id: "env_var",
    label: "Environment variables",
    writable: false,
  });
  store.set(replica.configurationAtom, record);
  store.set(requestClientAtom, MockRequestClient.create());
  store.set(activeUserConfigCategoryAtom, "display");
  render(
    <Provider store={store}>
      <TooltipProvider>
        <UserConfigForm />
      </TooltipProvider>
    </Provider>,
  );
  expect(screen.getByTestId("theme-select")).toBeDisabled();
  expect(
    screen.getByText("Overridden by Environment variables"),
  ).toBeInTheDocument();
});

it("opts into the async scheduler from Labs", async () => {
  const { client, store } = setup();
  act(() => store.set(activeUserConfigCategoryAtom, "labs"));
  const checkbox = screen.getByTestId("async-scheduler-checkbox");
  expect(checkbox).not.toBeChecked();
  fireEvent.click(checkbox);
  await waitFor(() =>
    expect(client.saveUserConfig).toHaveBeenCalledWith([
      { path: ["experimental", "async_scheduler"], value: true },
    ]),
  );
});
