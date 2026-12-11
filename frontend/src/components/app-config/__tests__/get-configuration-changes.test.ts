/* Copyright 2026 Marimo. All rights reserved. */

import { describe, expect, test } from "vitest";
import { getDirtyConfigurationChanges } from "../get-configuration-changes";

describe("getDirtyConfigurationChanges", () => {
  test("uses dirty form field paths and omits untouched values", () => {
    expect(
      getDirtyConfigurationChanges(
        {
          display: { theme: "dark", locale: null },
          runtime: { auto_reload: "lazy", dotenv: [".env"] },
        },
        { display: { theme: true, locale: true } },
      ),
    ).toEqual([
      { path: ["display", "theme"], value: "dark" },
      { path: ["display", "locale"], unset: true },
    ]);
  });

  test.each(["pylsp", "basedpyright", "pyrefly", "ty"])(
    "uses the enabled leaf for the %s toggle",
    (server) => {
      expect(
        getDirtyConfigurationChanges(
          {
            language_servers: { [server]: { enabled: true } },
          },
          { language_servers: { [server]: { enabled: true } } },
        ),
      ).toEqual([
        { path: ["language_servers", server, "enabled"], value: true },
      ]);
    },
  );

  test("includes unchanged entries when a collection changes", () => {
    expect(
      getDirtyConfigurationChanges(
        {
          ai: {
            custom_providers: {
              first: { base_url: "https://first", api_key: "********" },
              second: { base_url: "https://second" },
            },
          },
          runtime: { dotenv: [".env", ".env.local"] },
        },
        {
          ai: { custom_providers: { first: { base_url: true } } },
          runtime: { dotenv: [false, true] },
        },
      ),
    ).toEqual([
      {
        path: ["ai", "custom_providers"],
        value: {
          first: { base_url: "https://first", api_key: "********" },
          second: { base_url: "https://second" },
        },
      },
      { path: ["runtime", "dotenv"], value: [".env", ".env.local"] },
    ]);
  });

  test("sends empty collections when the final entry is removed", () => {
    expect(
      getDirtyConfigurationChanges(
        {
          ai: { custom_providers: {} },
          keymap: { overrides: {} },
        },
        {
          ai: { custom_providers: { removed: true } },
          keymap: { overrides: { removed: true } },
        },
      ),
    ).toEqual([
      { path: ["ai", "custom_providers"], value: {} },
      { path: ["keymap", "overrides"], value: {} },
    ]);
  });

  test("omits nested undefined properties in provider records", () => {
    expect(
      getDirtyConfigurationChanges(
        {
          ai: {
            custom_providers: {
              gateway: {
                base_url: "https://gateway",
                api_key: undefined,
                extra_headers: {
                  Authorization: undefined,
                  "X-Token": "********",
                },
              },
            },
          },
        },
        { ai: { custom_providers: true } },
      ),
    ).toEqual([
      {
        path: ["ai", "custom_providers"],
        value: {
          gateway: {
            base_url: "https://gateway",
            extra_headers: { "X-Token": "********" },
          },
        },
      },
    ]);
  });

  test("omits fields that are not dirty, including reverted collections", () => {
    expect(
      getDirtyConfigurationChanges(
        {
          runtime: { dotenv: [".env"] },
          ai: { custom_providers: { gateway: { api_key: "********" } } },
        },
        {
          runtime: { dotenv: [false] },
          ai: { custom_providers: { gateway: { api_key: false } } },
        },
      ),
    ).toEqual([]);
  });

  test("includes touched model lists once, even when cleared to defaults", () => {
    expect(
      getDirtyConfigurationChanges(
        {
          ai: {
            models: { custom_models: [], displayed_models: ["provider/model"] },
          },
        },
        { ai: { models: { displayed_models: true } } },
        { ai: { models: { custom_models: true } } },
      ),
    ).toEqual([
      { path: ["ai", "models", "displayed_models"], value: ["provider/model"] },
      { path: ["ai", "models", "custom_models"], value: [] },
    ]);
  });
});
