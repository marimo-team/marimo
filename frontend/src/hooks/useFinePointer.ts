/* Copyright 2026 Marimo. All rights reserved. */

import { useSyncExternalStore } from "react";
import { createSharedSubscription } from "@/utils/shared-resource";

/** Matches the media query that common.css uses to hide hover actions. */
const FINE_POINTER_QUERY = "(hover: hover) and (pointer: fine)";

function getQuery(): MediaQueryList | undefined {
  return window.matchMedia?.(FINE_POINTER_QUERY);
}

const subscribeToFinePointer = createSharedSubscription((notify) => {
  const query = getQuery();
  query?.addEventListener("change", notify);
  return () => query?.removeEventListener("change", notify);
});

function getSnapshot(): boolean {
  return getQuery()?.matches ?? false;
}

/**
 * Whether the primary input can hover precisely (mouse or trackpad).
 * Updates when the pointer capabilities change during a session.
 * Environments without `matchMedia` report `false`.
 */
export function useFinePointer(): boolean {
  return useSyncExternalStore(subscribeToFinePointer, getSnapshot, () => false);
}
