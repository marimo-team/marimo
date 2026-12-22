/* Copyright 2026 Marimo. All rights reserved. */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { AppConfigForm } from "../app-config-form";

const { saveAppConfig } = vi.hoisted(() => ({ saveAppConfig: vi.fn() }));
vi.mock("@/core/network/requests", () => ({
  useRequestClient: () => ({ saveAppConfig }),
}));
vi.mock("@/core/config/config", () => ({
  useAppConfig: () => ({
    width: "medium",
    sql_output: "native",
    auto_download: ["html"],
    css_file: "existing.css",
    app_title: "Existing title",
  }),
}));

beforeEach(() => {
  saveAppConfig.mockReset().mockResolvedValue(null);
});

it("saves only edited settings and allows returning to the inherited value", async () => {
  render(<AppConfigForm />);
  fireEvent.change(screen.getByTestId("app-width-select"), {
    target: { value: "full" },
  });
  await waitFor(() =>
    expect(saveAppConfig).toHaveBeenLastCalledWith({
      config: { width: "full" },
    }),
  );
  fireEvent.change(screen.getByTestId("app-width-select"), {
    target: { value: "medium" },
  });
  await waitFor(() =>
    expect(saveAppConfig).toHaveBeenLastCalledWith({
      config: { width: "medium" },
    }),
  );
});
