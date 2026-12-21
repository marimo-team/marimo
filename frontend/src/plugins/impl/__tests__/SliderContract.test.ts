/* Copyright 2026 Marimo. All rights reserved. */

import { Slider } from "@marimo-team/client/widgets";
import { describe, expect, it } from "vitest";
import { parseDataset } from "@/core/dom/htmlUtils";
import { SliderPlugin } from "../SliderPlugin";

// The browser converts wire keys such as "show-value" to "showValue".
function dataset(config: Record<string, unknown>, value: unknown) {
  const element = document.createElement("div");
  for (const [key, field] of Object.entries({
    ...config,
    "initial-value": value,
  })) {
    if (field !== undefined) {
      element.setAttribute(`data-${key}`, JSON.stringify(field));
    }
  }
  return parseDataset(element);
}

describe("slider contract", () => {
  const legacy = new SliderPlugin().validator;
  const range = { start: 0, stop: 2, label: null, steps: [] };

  it.each([
    { name: "defaults", config: range, value: 1.5 },
    { name: "nullable steps", config: { ...range, steps: null }, value: 0 },
    {
      name: "explicit steps and wire names",
      config: {
        ...range,
        label: "Size",
        step: 1,
        steps: [1, 3, 6],
        "show-value": true,
        "include-input": true,
        "full-width": true,
        orientation: "vertical",
      },
      value: 1,
    },
  ])("matches parsed output for $name", ({ config, value }) => {
    const parsed = Slider.config.parse(config);
    const state = Slider.state.parse({ value });
    expect(dataset(parsed, state.value)).toEqual(
      legacy.parse(dataset(config, value)),
    );
  });

  it.each([
    { name: "missing label", config: { ...range, label: undefined } },
    { name: "missing steps", config: { ...range, steps: undefined } },
    { name: "null step", config: { ...range, step: null } },
    { name: "null flag", config: { ...range, "show-value": null } },
    {
      name: "invalid orientation",
      config: { ...range, orientation: "diagonal" },
    },
    { name: "nonnumeric step", config: { ...range, steps: [1, "3"] } },
  ])("rejects $name", ({ config }) => {
    expect(legacy.safeParse(dataset(config, 1)).success).toBe(false);
    expect(Slider.config.safeParse(config).success).toBe(false);
  });

  it.each([undefined, null, "1"])("rejects value %s", (value) => {
    expect(legacy.safeParse(dataset(range, value)).success).toBe(false);
    expect(Slider.state.safeParse({ value }).success).toBe(false);
  });
});
