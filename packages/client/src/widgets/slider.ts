/* Copyright 2026 Marimo. All rights reserved. */
// Generated from marimo/_plugins/ui/_contracts. Do not edit.
// Regenerate with: pnpm --dir packages/client codegen:widgets

import * as zod from "zod";

export const sliderConfigDebounceDefault = false;
export const sliderConfigOrientationDefault = `horizontal`;
export const sliderConfigShowValueDefault = false;
export const sliderConfigIncludeInputDefault = false;
export const sliderConfigFullWidthDefault = false;

export const SliderConfig = zod.object({
  label: zod.union([zod.string(), zod.null()]),
  start: zod.union([zod.int(), zod.number()]),
  stop: zod.union([zod.int(), zod.number()]),
  step: zod.union([zod.int(), zod.number()]).optional(),
  steps: zod.union([
    zod.array(zod.union([zod.int(), zod.number()])),
    zod.null(),
  ]),
  debounce: zod.boolean().default(sliderConfigDebounceDefault),
  disabled: zod.boolean().optional(),
  orientation: zod
    .enum(["horizontal", "vertical"])
    .default(sliderConfigOrientationDefault),
  "show-value": zod.boolean().default(sliderConfigShowValueDefault),
  "include-input": zod.boolean().default(sliderConfigIncludeInputDefault),
  "full-width": zod.boolean().default(sliderConfigFullWidthDefault),
});

export type SliderConfig = zod.input<typeof SliderConfig>;
export type SliderConfigOutput = zod.output<typeof SliderConfig>;

export const SliderState = zod
  .object({
    value: zod.union([zod.int(), zod.number()]),
  })
  .describe("With explicit steps, value is the index of the selected item.");

export type SliderState = zod.input<typeof SliderState>;
export type SliderStateOutput = zod.output<typeof SliderState>;

export const Slider = {
  id: "marimo.ui.slider.v1",
  config: SliderConfig,
  state: SliderState,
  rpcs: {},
} as const;
