/* Copyright 2026 Marimo. All rights reserved. */

import { makeHostContract } from "../contract.ts";
import analysis from "./features/analysis.ts";
import emit from "./features/emit.ts";
import model from "./features/model.ts";

export const features = [analysis, emit, model] as const;
export const { Api, events } = makeHostContract(features);
