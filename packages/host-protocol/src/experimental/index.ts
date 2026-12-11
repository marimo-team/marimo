/* Copyright 2026 Marimo. All rights reserved. */

import { makeHostContract } from "../contract.ts";
import analysis from "./features/analysis.ts";
import emit from "./features/emit.ts";
import interruptTrace from "./features/interruptTrace.ts";

export const features = [analysis, emit, interruptTrace] as const;
export const { Api, events } = makeHostContract(features);
