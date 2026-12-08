/* Copyright 2026 Marimo. All rights reserved. */

import type { JsonValue } from "@marimo-team/client/protocol";
import type { JSX } from "react";
import type { ZodType } from "zod";
import type { FunctionSchemas, PluginFunctions } from "./core/rpc";

/**
 * State setter. Either a value or a function that takes the previous value and
 * returns the new value.
 */
export type Setter<S> = (value: S | ((prev: S) => S)) => void;

/**
 * Props for a plugin.
 */
export interface IPluginProps<S, D, F = {}> {
  /**
   * Host element.
   */
  host: HTMLElement;
  /** The host currently disallows edits to this model. */
  readOnly?: boolean;
  /** Share a temporary value across mounted views until the drag ends. */
  setPreview?: (value: S | undefined) => void;
  /**
   * The state of the plugin.
   */
  value: S;
  /**
   * Set the state of the plugin.
   */
  setValue: Setter<S>;
  /**
   * Plugin data.
   */
  data: D;

  /**
   * Functions that can be called from the plugin.
   */
  functions: F;

  /**
   * Children elements.
   */
  children?: React.ReactNode | undefined;
}

/**
 * Map of plugin data to stringified value.
 */
export type StringifiedPluginData<D> = {
  [K in keyof D]: string;
};

/**
 * A plugin.
 * @template S - the type of the state
 * @template P - the type of the props
 */
export interface IPlugin<
  S,
  D = Record<string, never>,
  F extends PluginFunctions = {},
> {
  cssStyles?: string[];
  /** Bind the plugin value and registered functions to a host model. */
  model?: {
    contract: string;
    legacyFunctions?: readonly string[];
    isValue: (value: unknown) => value is S & JsonValue;
  };
  /**
   * The html tag name to render the plugin.
   */
  tagName: string;

  /**
   * Validate the plugin data. Use [zod](https://zod.dev/) to validate the data.
   */
  validator: ZodType<D>;

  /**
   * Functions definitions and validation.
   */
  functions?: FunctionSchemas<F>;

  /**
   * Render the plugin.
   */
  render(props: IPluginProps<S, D, F>): JSX.Element;
}
