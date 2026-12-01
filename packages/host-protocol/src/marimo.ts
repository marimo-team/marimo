/* Copyright 2026 Marimo. All rights reserved. */

import { makeHostContract } from "./contract.ts";
import * as Experimental from "./experimental/index.ts";

export { defineNotebookExtension } from "./marimo/defineNotebookExtension.ts";
export const extensions = [] as const;
export const features = [...Experimental.features, ...extensions] as const;
export const { Api, events } = makeHostContract(features);
