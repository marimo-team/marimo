/* Copyright 2026 Marimo. All rights reserved. */

import { type Atom, atom } from "jotai/vanilla";
import { selectAtom } from "jotai/utils";
import { arrayShallowEquals } from "@/utils/arrays";

/**
 * Select cheap, immutable inputs before computing a view. Selectors still run
 * when the source changes; derive runs only when a selected input changes.
 * Return primitives or shared references, not newly allocated objects, in the
 * tuple. Create once (or inside an atomFamily), never during render.
 */
export function atomWithSelectedInputs<
  State,
  const Inputs extends readonly unknown[],
  View,
>(
  source: Atom<State>,
  select: (state: State) => Inputs,
  derive: (inputs: Inputs) => View,
): Atom<View> {
  const inputs = selectAtom(source, select, arrayShallowEquals);
  return atom((get) => derive(get(inputs)));
}
