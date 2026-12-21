/* Copyright 2026 Marimo. All rights reserved. */
import { atom } from "jotai";
import type { WasmHost } from "./host";

/** Tagged so the progress label and error message can't drift apart. */
export type WasmInitState =
  | { kind: "loading"; message: string }
  | { kind: "ready" }
  | { kind: "error"; message: string };

export const wasmInitStateAtom = atom<WasmInitState>({
  kind: "loading",
  message: "Initializing...",
});

export const wasmNotebookInitializedAtom = atom(false);

// Each new write restarts autosave, even when an earlier capture is in flight.
export const workspaceVersionAtom = atom(0);
export const wasmHostAtom = atom<WasmHost | undefined>(undefined);
