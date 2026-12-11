/* Copyright 2026 Marimo. All rights reserved. */
import { renderHook } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { useConfigActions } from "../useConfigActions";

const { saveAppConfig } = vi.hoisted(() => ({ saveAppConfig: vi.fn() }));
vi.mock("@/core/network/requests", () => ({
  useRequestClient: () => ({ saveAppConfig }),
}));
vi.mock("@/core/config/config", () => ({
  useResolvedMarimoConfig: () => [
    { display: {}, completion: {}, keymap: {}, runtime: {} },
  ],
  useAppConfig: () => ({
    width: "medium",
    sql_output: "native",
    auto_download: ["html"],
    css_file: "inherited.css",
    html_head_file: "head.html",
  }),
}));

it("changes width without persisting inherited settings", () => {
  const { result } = renderHook(useConfigActions);
  const action = result.current.find(
    (action) => action.label === "App config > Set width=full",
  );
  expect(action).toBeDefined();
  action?.handle();
  expect(saveAppConfig).toHaveBeenCalledExactlyOnceWith({
    config: { width: "full" },
  });
});
