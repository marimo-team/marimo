/* Copyright 2026 Marimo. All rights reserved. */
// Generated from marimo/_plugins/ui/_contracts. Do not edit.
// Regenerate with: pnpm --dir packages/client codegen:widgets

import * as zod from "zod";

const AnyWidgetEsmSpecShape = {
  /** URL from which the view imports the module. */
  url: zod.string().describe("URL from which the view imports the module."),
  /** Source hash used to detect code changes. */
  hash: zod.string().describe("Source hash used to detect code changes."),
};

/** Kernel-provided module for a widget view. */
export const AnyWidgetEsmSpec: zod.ZodObject<typeof AnyWidgetEsmSpecShape> = zod
  .object(AnyWidgetEsmSpecShape)
  .describe("Kernel-provided module for a widget view.");

export type AnyWidgetEsmSpec = zod.input<typeof AnyWidgetEsmSpec>;
/** Kernel-provided module for a widget view. */
export type AnyWidgetEsmSpecOutput = zod.output<typeof AnyWidgetEsmSpec>;

const AnyWidgetConfigShape = {
  /** Module to render, or null for a model without its own ESM. */
  esm_spec: zod
    .union([AnyWidgetEsmSpec, zod.null()])
    .describe("Module to render, or null for a model without its own ESM."),
};

/** Module metadata shared by all views of a comm. */
export const AnyWidgetConfig: zod.ZodObject<typeof AnyWidgetConfigShape> = zod
  .object(AnyWidgetConfigShape)
  .describe("Module metadata shared by all views of a comm.");

export type AnyWidgetConfig = zod.input<typeof AnyWidgetConfig>;
/** Module metadata shared by all views of a comm. */
export type AnyWidgetConfigOutput = zod.output<typeof AnyWidgetConfig>;

export const AnyWidgetJsonValue = zod.json();

export type AnyWidgetJsonValue = zod.input<typeof AnyWidgetJsonValue>;
export type AnyWidgetJsonValueOutput = zod.output<typeof AnyWidgetJsonValue>;

export const AnyWidgetState = zod.record(zod.string(), AnyWidgetJsonValue);

export type AnyWidgetState = zod.input<typeof AnyWidgetState>;
export type AnyWidgetStateOutput = zod.output<typeof AnyWidgetState>;

/**
 * Synchronized traits of one widget comm.
 *
 * The widget defines its trait names. All views and marimo wrappers share the comm ID. Each child comm has its own model. Custom messages carry JSON and optional binary buffers to live listeners only.
 */
export const AnyWidget = {
  id: "anywidget.v1",
  config: AnyWidgetConfig,
  state: AnyWidgetState,
  messages: AnyWidgetJsonValue,
  rpcs: {},
} as const;
