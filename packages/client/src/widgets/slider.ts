/* Copyright 2026 Marimo. All rights reserved. */
// Generated from marimo/_plugins/ui/_contracts. Do not edit.
// Regenerate with: pnpm --dir packages/client codegen:widgets

import * as zod from "zod";

export const sliderConfigDebounceDefault = false;
export const sliderConfigOrientationDefault = `horizontal`;
export const sliderConfigShowValueDefault = false;
export const sliderConfigIncludeInputDefault = false;
export const sliderConfigFullWidthDefault = false;

const SliderConfigShape = {
  /** Rendered HTML label. Null hides the label. */
  label: zod
    .union([zod.string(), zod.null()])
    .describe("Rendered HTML label. Null hides the label."),
  /** Lowest position, inclusive. Zero for explicit steps. */
  start: zod
    .union([zod.int(), zod.number()])
    .describe("Lowest position, inclusive. Zero for explicit steps."),
  /** Highest position, inclusive. The last index for explicit steps. */
  stop: zod
    .union([zod.int(), zod.number()])
    .describe(
      "Highest position, inclusive. The last index for explicit steps.",
    ),
  /** Increment between positions. The editor defaults to 1. Explicit steps use 1. */
  step: zod
    .union([zod.int(), zod.number()])
    .optional()
    .describe(
      "Increment between positions. The editor defaults to 1. Explicit steps use 1.",
    ),
  /** Numbers in slider order. An empty list or null selects a numeric range. */
  steps: zod
    .union([zod.array(zod.union([zod.int(), zod.number()])), zod.null()])
    .describe(
      "Numbers in slider order. An empty list or null selects a numeric range.",
    ),
  /** Send the position when the drag ends. By default, send each change. */
  debounce: zod
    .boolean()
    .default(sliderConfigDebounceDefault)
    .describe(
      "Send the position when the drag ends. By default, send each change.",
    ),
  /** Disable interaction and reject writes. Omit to allow changes. */
  disabled: zod
    .boolean()
    .optional()
    .describe("Disable interaction and reject writes. Omit to allow changes."),
  /** Direction of the slider track. Defaults to horizontal. */
  orientation: zod
    .enum(["horizontal", "vertical"])
    .default(sliderConfigOrientationDefault)
    .describe("Direction of the slider track. Defaults to horizontal."),
  /** Show the selected number beside the slider. Hidden by default. */
  "show-value": zod
    .boolean()
    .default(sliderConfigShowValueDefault)
    .describe("Show the selected number beside the slider. Hidden by default."),
  /** Show a numeric input for the displayed number. Hidden by default. */
  "include-input": zod
    .boolean()
    .default(sliderConfigIncludeInputDefault)
    .describe(
      "Show a numeric input for the displayed number. Hidden by default.",
    ),
  /** Stretch a horizontal slider to the container width. Defaults to false. */
  "full-width": zod
    .boolean()
    .default(sliderConfigFullWidthDefault)
    .describe(
      "Stretch a horizontal slider to the container width. Defaults to false.",
    ),
};

/** Bounds, display options and input behavior for the slider. */
export const SliderConfig: zod.ZodObject<typeof SliderConfigShape> = zod
  .object(SliderConfigShape)
  .describe("Bounds, display options and input behavior for the slider.");

export type SliderConfig = zod.input<typeof SliderConfig>;
/** Bounds, display options and input behavior for the slider. */
export type SliderConfigOutput = zod.output<typeof SliderConfig>;

const SliderStateShape = {
  /** For explicit steps, send a zero-based index and display steps[value]. For a numeric range, send the selected number. */
  value: zod
    .union([zod.int(), zod.number()])
    .describe(
      "For explicit steps, send a zero-based index and display steps[value]. For a numeric range, send the selected number.",
    ),
};

/** The current position of the slider. */
export const SliderState: zod.ZodObject<typeof SliderStateShape> = zod
  .object(SliderStateShape)
  .describe("The current position of the slider.");

export type SliderState = zod.input<typeof SliderState>;
/** The current position of the slider. */
export type SliderStateOutput = zod.output<typeof SliderState>;

/**
 * Select a number from a range or a list of steps.
 *
 * All views share the confirmed position. Each view can preview a drag locally. Writes must be finite and within the inclusive bounds. Integer sliders reject fractional positions.
 */
export const Slider = {
  id: "marimo.ui.slider.v1",
  config: SliderConfig,
  state: SliderState,
  rpcs: {},
} as const;
