/* Copyright 2026 Marimo. All rights reserved. */

import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import { createStore, Provider } from "jotai";
import { expect, it, vi } from "vitest";
import { MockRequestClient } from "@/__mocks__/requests";
import { TooltipProvider } from "@/components/ui/tooltip";
import { alertAtom, useAlertActions } from "@/core/alerts/state";
import {
  defaultUserConfig,
  type PackageManagerName,
} from "@/core/config/config-schema";
import {
  configurationRecord,
  seedConfiguration,
} from "@/__mocks__/configuration";
import { requestClientAtom } from "@/core/network/requests";
import { sandboxAtom } from "@/core/packages/sandbox-state";
import { Deferred } from "@/utils/Deferred";
import { PackageAlert } from "../package-alert";

vi.mock("@/hooks/usePackageMetadata", () => ({
  usePackageMetadata: () => ({
    data: { versions: ["1.2.3"], extras: [] },
    error: null,
    isPending: false,
  }),
}));

function mountPackageAlert({
  configuredManager,
  sandboxBackend,
  source = "kernel",
  packages = ["polars"],
}: {
  configuredManager: PackageManagerName;
  sandboxBackend: "uv" | "pixi" | null;
  source?: "kernel" | "server";
  packages?: string[];
}) {
  const store = createStore();
  const client = MockRequestClient.create();
  const config = defaultUserConfig();
  const replica = seedConfiguration(store, {
    ...config,
    package_management: { manager: configuredManager },
  });
  store.set(requestClientAtom, client);
  store.set(
    sandboxAtom,
    sandboxBackend
      ? {
          backend: sandboxBackend,
          manifest: "",
          filename: "notebook.py",
        }
      : null,
  );
  store.set(alertAtom, {
    ...store.get(alertAtom),
    packageAlert: {
      id: "missing-package",
      kind: "missing",
      packages,
      isolated: true,
      source,
    },
  });
  render(
    <Provider store={store}>
      <TooltipProvider>
        <PackageAlert />
      </TooltipProvider>
    </Provider>,
  );
  return { client, store, replica };
}

it("keeps a server requirement visible until its installation finishes", async () => {
  const requirement = "pydantic-ai-slim[openai]>=2.34.0,<3.0.0";
  const { client, store } = mountPackageAlert({
    configuredManager: "uv",
    sandboxBackend: null,
    source: "server",
    packages: [requirement],
  });
  const { result: actions } = renderHook(useAlertActions, {
    wrapper: ({ children }) => <Provider store={store}>{children}</Provider>,
  });
  const installation = new Deferred<null>();
  client.sendInstallMissingPackages.mockReturnValueOnce(installation.promise);

  expect(screen.getByText(requirement)).toBeVisible();
  expect(screen.queryByDisplayValue("latest")).not.toBeInTheDocument();
  fireEvent.click(screen.getByTestId("install-packages-button"));
  expect(client.sendInstallMissingPackages).toHaveBeenCalledExactlyOnceWith({
    manager: "uv",
    versions: { [requirement]: "" },
    source: "server",
  });
  expect(screen.getByRole("button", { name: "Installing…" })).toBeDisabled();
  act(() =>
    actions.current.addMissingPackageAlert({
      kind: "missing",
      isolated: true,
      source: "server",
      packages: [requirement],
    }),
  );
  expect(screen.getByText(requirement)).toBeVisible();

  await act(async () => installation.resolve(null));
  expect(screen.queryByText(requirement)).not.toBeInTheDocument();
});

it("allows retrying a failed server package installation", async () => {
  const { client } = mountPackageAlert({
    configuredManager: "uv",
    sandboxBackend: null,
    source: "server",
  });
  client.sendInstallMissingPackages.mockRejectedValueOnce(
    new Error("Installation failed"),
  );

  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Install" }));
  });

  expect(screen.getByRole("button", { name: "Install" })).toBeEnabled();
});

it.each(["uv", "pixi"] as const)(
  "shows the fixed %s manager for a sandbox",
  (sandboxBackend) => {
    const { client } = mountPackageAlert({
      configuredManager: sandboxBackend === "uv" ? "pixi" : "uv",
      sandboxBackend,
    });

    const managerSelect = screen.getByTestId("install-package-manager-select");
    expect(managerSelect).toHaveValue(sandboxBackend);
    expect(managerSelect).toBeDisabled();

    fireEvent.click(screen.getByTestId("install-packages-button"));
    expect(client.sendInstallMissingPackages).toHaveBeenCalledWith(
      expect.objectContaining({ manager: sandboxBackend }),
    );
  },
);

it("keeps the configured package manager selectable outside a sandbox", () => {
  mountPackageAlert({ configuredManager: "uv", sandboxBackend: null });

  const managerSelect = screen.getByTestId("install-package-manager-select");
  expect(managerSelect).toHaveValue("uv");
  expect(managerSelect).not.toBeDisabled();
});

it("removes an extra absent from available choices through a keyboard menu item", async () => {
  const { client } = mountPackageAlert({
    configuredManager: "uv",
    sandboxBackend: null,
    packages: ["polars[dev]"],
  });
  fireEvent.keyDown(screen.getByRole("button", { name: "dev" }), {
    key: "ArrowDown",
  });
  const remove = await screen.findByRole("menuitem", { name: "Remove dev" });
  fireEvent.keyDown(remove, { key: "Enter" });
  fireEvent.click(screen.getByTestId("install-packages-button"));
  expect(client.sendInstallMissingPackages).toHaveBeenCalledExactlyOnceWith({
    manager: "uv",
    source: "kernel",
    versions: { polars: "" },
  });
});

it("installs a selected version in a Pixi sandbox", () => {
  const { client } = mountPackageAlert({
    configuredManager: "uv",
    sandboxBackend: "pixi",
  });

  fireEvent.change(screen.getByDisplayValue("latest"), {
    target: { value: "1.2.3" },
  });
  fireEvent.click(screen.getByTestId("install-packages-button"));
  expect(client.sendInstallMissingPackages).toHaveBeenCalledExactlyOnceWith({
    manager: "pixi",
    versions: { polars: "1.2.3" },
    source: "kernel",
  });
});

it("does not offer version selection for Pixi outside a sandbox", () => {
  mountPackageAlert({ configuredManager: "pixi", sandboxBackend: null });

  expect(screen.queryByDisplayValue("latest")).not.toBeInTheDocument();
});

it("uses the configured package manager for a server installation", () => {
  const { client } = mountPackageAlert({
    configuredManager: "uv",
    sandboxBackend: "pixi",
    source: "server",
  });

  expect(
    screen.queryByTestId("install-package-manager-select"),
  ).not.toBeInTheDocument();

  fireEvent.click(screen.getByTestId("install-packages-button"));
  expect(client.sendInstallMissingPackages).toHaveBeenCalledExactlyOnceWith({
    manager: "uv",
    versions: { polars: "" },
    source: "server",
  });
});

it("accepts remote manager updates after a successful save", async () => {
  const { client, store, replica } = mountPackageAlert({
    configuredManager: "pip",
    sandboxBackend: null,
  });
  const saved = Promise.withResolvers<null>();
  client.saveUserConfig.mockReturnValueOnce(saved.promise);
  fireEvent.change(screen.getByTestId("install-package-manager-select"), {
    target: { value: "uv" },
  });
  await waitFor(() =>
    expect(client.saveUserConfig).toHaveBeenCalledExactlyOnceWith([
      { path: ["package_management", "manager"], value: "uv" },
    ]),
  );
  const confirmed = defaultUserConfig();
  confirmed.package_management.manager = "uv";
  act(() =>
    store.set(replica.configurationAtom, configurationRecord(confirmed)),
  );
  await act(async () => saved.resolve(null));
  confirmed.package_management.manager = "pip";
  act(() =>
    store.set(replica.configurationAtom, configurationRecord(confirmed)),
  );
  expect(screen.getByTestId("install-package-manager-select")).toHaveValue(
    "pip",
  );
  fireEvent.click(screen.getByTestId("install-packages-button"));
  expect(client.sendInstallMissingPackages).toHaveBeenCalledWith(
    expect.objectContaining({ manager: "pip" }),
  );
});

it("keeps a newer manager draft when an earlier save succeeds", async () => {
  const { client, store, replica } = mountPackageAlert({
    configuredManager: "pip",
    sandboxBackend: null,
  });
  const first = Promise.withResolvers<null>();
  const second = Promise.withResolvers<null>();
  client.saveUserConfig
    .mockReturnValueOnce(first.promise)
    .mockReturnValueOnce(second.promise);
  fireEvent.change(screen.getByTestId("install-package-manager-select"), {
    target: { value: "uv" },
  });
  await waitFor(() => expect(client.saveUserConfig).toHaveBeenCalledTimes(1));
  fireEvent.change(screen.getByTestId("install-package-manager-select"), {
    target: { value: "pixi" },
  });
  await waitFor(() => expect(client.saveUserConfig).toHaveBeenCalledTimes(2));
  await act(async () => first.resolve(null));
  const confirmed = defaultUserConfig();
  confirmed.package_management.manager = "uv";
  act(() =>
    store.set(replica.configurationAtom, configurationRecord(confirmed)),
  );
  expect(screen.getByTestId("install-package-manager-select")).toHaveValue(
    "pixi",
  );
  await act(async () => second.resolve(null));
});
