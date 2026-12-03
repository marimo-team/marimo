/* Copyright 2026 Marimo. All rights reserved. */

import { makeHostContract } from "./contract.ts";
import * as Experimental from "./experimental/index.ts";
import breakpoints from "./marimo/breakpoints.ts";
import dataSources from "./marimo/dataSources.ts";

export { defineHostExtension } from "./marimo/defineHostExtension.ts";
export const extensions = [breakpoints, dataSources] as const;
export const features = [...Experimental.features, ...extensions] as const;
export const { Api, events } = makeHostContract(features);
