/* Copyright 2026 Marimo. All rights reserved. */

import { useSyncExternalStore } from "react";

/** Matches the media query that common.css uses to hide hover actions. */
const FINE_POINTER_QUERY = "(hover: hover) and (pointer: fine)";

/** One shared media query list, so many consumers add one listener. */
let query: MediaQueryList | undefined;
const subscribers = new Set<() => void>();

function notify() {
  for (const callback of subscribers) {
    callback();
  }
}

function subscribe(callback: () => void) {
  if (subscribers.size === 0) {
    query = window.matchMedia?.(FINE_POINTER_QUERY);
    query?.addEventListener("change", notify);
  }
  subscribers.add(callback);
  return () => {
    subscribers.delete(callback);
    if (subscribers.size === 0) {
      query?.removeEventListener("change", notify);
      query = undefined;
    }
  };
}

function getSnapshot() {
  return (query ?? window.matchMedia?.(FINE_POINTER_QUERY))?.matches ?? false;
}

/**
 * Whether the primary input can hover precisely (mouse or trackpad).
 * Updates when the pointer capabilities change during a session.
 * Environments without `matchMedia` report `false`.
 */
export function useFinePointer(): boolean {
  return useSyncExternalStore(subscribe, getSnapshot, () => false);
}
