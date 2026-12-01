/* Copyright 2026 Marimo. All rights reserved. */

import { atom, createStore } from "jotai/vanilla";
import { expect, it, vi } from "vitest";
import { atomWithSelectedInputs } from "../atom-with-selected-inputs";

it("skips derivation and notification for unrelated updates, including after remount", () => {
  const source = atom({ selected: { count: 1 }, unrelated: 0 });
  const derive = vi.fn(
    ([value]: readonly [{ count: number }]) => value.count * 2,
  );
  const view = atomWithSelectedInputs(
    source,
    (state) => [state.selected],
    derive,
  );
  const store = createStore();
  const notify = vi.fn();
  let release = store.sub(view, notify);
  expect(store.get(view)).toBe(2);
  derive.mockClear();
  store.set(source, (state) => ({ ...state, unrelated: 1 }));
  expect(derive).not.toHaveBeenCalled();
  expect(notify).not.toHaveBeenCalled();
  store.set(source, (state) => ({ ...state, selected: { count: 2 } }));
  expect(derive).toHaveBeenCalledTimes(1);
  expect(notify).toHaveBeenCalledTimes(1);
  release();
  store.set(source, (state) => ({ ...state, selected: { count: 3 } }));
  release = store.sub(view, notify);
  expect(store.get(view)).toBe(6);
  release();
});

it("keeps memoization local to each store", () => {
  const source = atom({ count: 1 });
  const view = atomWithSelectedInputs(
    source,
    (state) => [state.count],
    ([count]) => ({ count }),
  );
  const first = createStore();
  const second = createStore();
  const original = second.get(view);
  first.set(source, { count: 2 });
  expect(first.get(view)).toEqual({ count: 2 });
  expect(second.get(view)).toBe(original);
});
