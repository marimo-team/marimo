/* Copyright 2026 Marimo. All rights reserved. */

import { type Atom, useAtomValue } from "jotai";
import { useMemo } from "react";

/**
 * Define at module scope. Each mount keeps its atom until the key changes;
 * React owns subscription cleanup. Accepts atom families or atom factories.
 * Family cache eviction remains the owner's responsibility.
 */
export function createKeyedAtomHook<Key, Value>(
  createAtom: (key: Key) => Atom<Value>,
) {
  return function useKeyedAtom(key: Key): Value {
    const selected = useMemo(() => createAtom(key), [key]);
    return useAtomValue(selected);
  };
}
