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
import { aiSettingsSubTabAtom } from "../state";
import { ConfigButton } from "../app-config-button";
import { MockRequestClient } from "@/__mocks__/requests";
import { resolvedMarimoConfigAtom } from "@/core/config/config";
import { defaultUserConfig } from "@/core/config/config-schema";
import { kioskModeAtom, viewStateAtom } from "@/core/mode";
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
  next.display.notebook_width = "full";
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

it("edits shadowed values, flushes to the original source and resets only the selected layer", async () => {
  const { store, replica, client } = setup();
  if (!replica) {
    throw new Error("Expected notebook");
  }
  const config = defaultUserConfig();
  config.display.theme = "dark";
  const record = configurationRecord(config);
  record.sources.push(
    { id: "project", label: "/project/pyproject.toml", writable: true },
    { id: "notebook", label: "Notebook", writable: true },
  );
  record.source_values = {
    user: { display: { theme: "light" } },
    project: { display: { theme: "dark" } },
    notebook: { display: { theme: "dark" } },
  };
  record.provenance = [{ path: ["display", "theme"], source_id: "notebook" }];
  act(() => store.set(replica.configurationAtom, record));
  const theme = () => screen.getByTestId("theme-select");
  expect(theme()).toHaveValue("light");
  expect(theme()).toBeEnabled();
  fireEvent.change(theme(), { target: { value: "system" } });
  await act(async () => Promise.resolve());
  expect(screen.queryByText(/Overridden by Project/)).toBeNull();
  const originalLabel = screen
    .getByRole("button", { name: /Overridden by Notebook/ })
    .closest("[data-setting]");
  const bounds = vi
    .spyOn(HTMLElement.prototype, "getBoundingClientRect")
    .mockImplementation(function (this: HTMLElement) {
      if (this.dataset.setting !== "display.theme") {
        return new DOMRect();
      }
      return new DOMRect(0, this === originalLabel ? 120 : 300, 100, 20);
    });
  fireEvent.click(
    screen.getByRole("button", { name: /Overridden by Notebook/ }),
  );
  await waitFor(() =>
    expect(client.saveUserConfig).toHaveBeenCalledWith(
      [{ path: ["display", "theme"], value: "system" }],
      "user",
    ),
  );
  await screen.findByRole("tab", { name: "Notebook", selected: true });
  bounds.mockRestore();
  expect(theme().closest('[role="tabpanel"]')?.scrollTop).toBe(180);
  expect(theme()).toHaveValue("dark");
  expect(
    screen.getByRole("tab", { name: "Notebook", selected: true }),
  ).toBeVisible();
  fireEvent.mouseDown(screen.getByRole("tab", { name: "Project" }), {
    button: 0,
  });
  expect(await screen.findByTitle("Modified in Project")).toBeVisible();
  expect(screen.getByText("pyproject.toml")).toBeVisible();
  expect(screen.getByText("/project/")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "Reset display.theme" }));
  await waitFor(() =>
    expect(client.saveUserConfig).toHaveBeenLastCalledWith(
      [{ path: ["display", "theme"], unset: true }],
      "project",
    ),
  );
  act(() =>
    store.set(replica.configurationAtom, {
      ...record,
      source_values: { ...record.source_values, project: {} },
    }),
  );
  expect(screen.queryByTitle("Modified in Project")).toBeNull();
  expect(
    screen.queryByRole("button", { name: /Inherited from User/ }),
  ).toBeNull();
  fireEvent.click(
    screen.getByRole("button", { name: /Overridden by Notebook/ }),
  );
  await waitFor(() =>
    expect(screen.getByRole("tab", { name: "Notebook" })).toHaveAttribute(
      "aria-selected",
      "true",
    ),
  );
  fireEvent.change(theme(), { target: { value: "light" } });
  await waitFor(() =>
    expect(client.saveUserConfig).toHaveBeenLastCalledWith(
      [{ path: ["display", "theme"], value: "light" }],
      "notebook",
    ),
  );
});

it("uses backend defaults beneath notebook overrides and follows inherited settings", async () => {
  const { store, replica, client } = setup();
  if (!replica) {
    throw new Error("Expected notebook");
  }
  const config = defaultUserConfig();
  config.display.theme = "dark";
  const record = configurationRecord(config);
  record.sources.push({ id: "notebook", label: "Notebook", writable: true });
  record.source_values = {
    default: { display: { theme: "light" } },
    user: { display: { code_lens: false } },
    notebook: { display: { theme: "dark" } },
  };
  record.provenance = [{ path: ["display", "theme"], source_id: "notebook" }];
  act(() => store.set(replica.configurationAtom, record));
  expect(screen.getByTestId("theme-select")).toHaveValue("light");
  expect(screen.queryByRole("tab", { name: "Project" })).toBeNull();
  expect(
    screen.queryByRole("button", { name: "Reset display.theme" }),
  ).toBeNull();
  fireEvent.click(
    screen.getByRole("button", { name: /Overridden by Notebook/ }),
  );
  fireEvent.click(
    await screen.findByRole("button", { name: /Inherited from User/ }),
  );
  await waitFor(() =>
    expect(screen.getByRole("tab", { name: "User" })).toHaveAttribute(
      "aria-selected",
      "true",
    ),
  );
  expect(screen.getByText("Code lens").parentElement).toHaveFocus();
  expect(client.saveUserConfig).not.toHaveBeenCalled();
});

it("opens the Notebook display settings directly from the gear", async () => {
  const store = createStore();
  store.set(requestClientAtom, MockRequestClient.create());
  const replica = seedConfiguration(store);
  const record = configurationRecord();
  record.sources.push({ id: "notebook", label: "Notebook", writable: true });
  record.source_values.notebook = {};
  store.set(replica.configurationAtom, record);
  render(
    <Provider store={store}>
      <TooltipProvider>
        <ConfigButton />
      </TooltipProvider>
    </Provider>,
  );
  fireEvent.click(screen.getByTestId("app-config-button"));
  expect(await screen.findByRole("dialog", { name: "Settings" })).toBeVisible();
  expect(
    screen.getByRole("tab", { name: "Notebook", selected: true }),
  ).toBeVisible();
  expect(screen.getByLabelText("Notebook width")).toBeVisible();
  expect(screen.queryByLabelText("App title")).toBeNull();
  fireEvent.click(
    screen.getByRole("button", { name: "About notebook settings" }),
  );
  expect(
    await screen.findByRole("dialog", { name: "About notebook settings" }),
  ).toHaveTextContent("They travel with the file when you share it.");
});

it("tracks editing access when another tab takes over and returns control", () => {
  const { store, client } = setup();
  act(() => store.set(kioskModeAtom, true));
  expect(screen.getByTestId("theme-select")).toBeDisabled();
  expect(screen.getByRole("button", { name: "Take over" })).toHaveAttribute(
    "type",
    "button",
  );
  act(() => store.set(kioskModeAtom, false));
  expect(screen.getByTestId("theme-select")).toBeEnabled();
  expect(screen.queryByRole("button", { name: "Take over" })).toBeNull();
  expect(client.saveUserConfig).not.toHaveBeenCalled();
});

async function openAiSettings(source: string) {
  const { store, replica } = setup();
  if (!replica) {
    throw new Error("Expected notebook");
  }
  const record = configurationRecord();
  record.sources.push(
    { id: "project", label: "marimo.toml", writable: true },
    { id: "notebook", label: "demo.py", writable: true },
  );
  act(() => {
    store.set(replica.configurationAtom, record);
    store.set(activeUserConfigCategoryAtom, "ai");
    store.set(
      aiSettingsSubTabAtom,
      source === "Project" ? "ai-providers" : "ai-features",
    );
  });
  fireEvent.mouseDown(screen.getByRole("tab", { name: source }), {
    button: 0,
  });
  await screen.findByRole("tab", { name: source, selected: true });
}

it("shows provider guidance only inside the project AI providers tab", async () => {
  await openAiSettings("Project");
  const link = "Edit AI providers in User settings";
  fireEvent.mouseDown(screen.getByRole("tab", { name: "AI features" }), {
    button: 0,
  });
  expect(screen.queryByRole("button", { name: link })).toBeNull();
  fireEvent.mouseDown(screen.getByRole("tab", { name: "AI providers" }), {
    button: 0,
  });
  expect(screen.getByRole("button", { name: link })).toBeVisible();
  expect(screen.getByRole("tab", { name: "AI models" })).toBeEnabled();
});

it.each(["Project", "Notebook"])(
  "opens User AI providers from %s settings",
  async (source) => {
    await openAiSettings(source);
    expect(screen.queryByRole("button", { name: "Add provider" })).toBeNull();
    fireEvent.click(
      screen.getByRole("button", {
        name: "Edit AI providers in User settings",
      }),
    );
    await screen.findByRole("tab", { name: "User", selected: true });
    expect(
      screen.getByRole("tab", { name: "AI providers", selected: true }),
    ).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: /OpenAI$/ }));
    expect(screen.getByTestId("ai-openai-api-key-input")).toBeEnabled();
  },
);
