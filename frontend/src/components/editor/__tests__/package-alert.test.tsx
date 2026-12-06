/* Copyright 2026 Marimo. All rights reserved. */

import { fireEvent, render, screen } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import { expect, it, vi } from "vitest";
import { MockRequestClient } from "@/__mocks__/requests";
import { TooltipProvider } from "@/components/ui/tooltip";
import { alertAtom } from "@/core/alerts/state";
import {
  defaultUserConfig,
  type PackageManagerName,
} from "@/core/config/config-schema";
import { userConfigAtom } from "@/core/config/config";
import { requestClientAtom } from "@/core/network/requests";
import { sandboxAtom } from "@/core/packages/sandbox-state";
import {
  buildPackageRequirement,
  PackageAlert,
  parsePackageRequirement,
} from "../package-alert";

const { usePackageMetadata } = vi.hoisted(() => ({
  usePackageMetadata: vi.fn((_packageName: string) => ({
    data: { versions: ["1.2.3"], extras: [] as string[] },
    error: null,
    isPending: false,
  })),
}));
vi.mock("@/hooks/usePackageMetadata", () => ({ usePackageMetadata }));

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
  store.set(userConfigAtom, {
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
  return client;
}

it.each(["uv", "pixi"] as const)(
  "shows the fixed %s manager for a sandbox",
  (sandboxBackend) => {
    const client = mountPackageAlert({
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
  const client = mountPackageAlert({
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
  const client = mountPackageAlert({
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
  const client = mountPackageAlert({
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

// Keep in sync with `test_package_requirement_matches_frontend_parser`.
it.each([
  ["polars", { name: "polars", extras: [], specifier: "" }],
  ["polars[pyarrow]", { name: "polars", extras: ["pyarrow"], specifier: "" }],
  ["duckdb>=1.0.0", { name: "duckdb", extras: [], specifier: ">=1.0.0" }],
  [
    "polars[pyarrow, sql]>=1.9.0,<2",
    { name: "polars", extras: ["pyarrow", "sql"], specifier: ">=1.9.0,<2" },
  ],
  ["duckdb(>=1.0.0)", { name: "duckdb", extras: [], specifier: "(>=1.0.0)" }],
  ["duckdb (>=1.0.0)", { name: "duckdb", extras: [], specifier: "(>=1.0.0)" }],
  ["\tduckdb>=1", { name: "duckdb", extras: [], specifier: ">=1" }],
])("parses %j", (requirement, expected) => {
  expect(parsePackageRequirement(requirement)).toEqual(expected);
  const { name, extras, specifier } = expected;
  expect(
    parsePackageRequirement(buildPackageRequirement(name, extras, specifier)),
  ).toEqual(expected);
});

it("installs an upgrade with its version range", () => {
  usePackageMetadata.mockClear();
  const client = mountPackageAlert({
    configuredManager: "uv",
    sandboxBackend: null,
    packages: ["polars[pyarrow]>=1.9.0"],
  });

  expect(screen.getByText(">=1.9.0")).toBeInTheDocument();
  expect(usePackageMetadata).toHaveBeenCalledWith("polars");
  expect(usePackageMetadata).not.toHaveBeenCalledWith(
    expect.stringContaining(">="),
  );

  fireEvent.click(screen.getByTestId("install-packages-button"));
  expect(client.sendInstallMissingPackages).toHaveBeenCalledExactlyOnceWith({
    manager: "uv",
    source: "kernel",
    versions: { "polars[pyarrow]>=1.9.0": "" },
  });
});

it("replaces the version range with a pinned version", () => {
  const client = mountPackageAlert({
    configuredManager: "uv",
    sandboxBackend: null,
    packages: ["duckdb>=1.0.0"],
  });

  fireEvent.change(screen.getByDisplayValue("latest"), {
    target: { value: "1.2.3" },
  });
  expect(screen.queryByText(">=1.0.0")).not.toBeInTheDocument();

  fireEvent.click(screen.getByTestId("install-packages-button"));
  expect(client.sendInstallMissingPackages).toHaveBeenCalledExactlyOnceWith({
    manager: "uv",
    source: "kernel",
    versions: { duckdb: "1.2.3" },
  });
});
