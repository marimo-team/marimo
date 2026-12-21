/* Copyright 2026 Marimo. All rights reserved. */

import type { PyodideInterface } from "pyodide";

export interface WasmSnapshot {
  /** Notebook path relative to `/marimo`. */
  filename: string;
  contents: string;
  /** Structured-cloneable output of the workspace adapter. */
  workspace?: unknown;
}

export interface WasmEditor {
  /** Save before closing. Rejects if the save fails or newer edits remain. */
  flush(): Promise<void>;
  /** Read the current notebook and files without saving or clearing dirty state. */
  snapshot(): Promise<WasmSnapshot>;
}

/** Pass as `wasmHost` to `mount()` to own the notebook filename and storage. */
export interface WasmHost {
  /** Structured-cloneable input for `mountWorkspace`. Omit for notebook-only storage. */
  workspace?: unknown;
  /** Resolve once storage accepts the snapshot. Reject to keep changes pending. */
  persist(snapshot: WasmSnapshot): Promise<void>;
  /** Called on connection. Return a function to clean up on disconnect. */
  connect?(editor: WasmEditor): (() => void) | undefined;
  /** Reports whether the notebook or its files have unsaved changes. */
  onDirtyChange?(dirty: boolean): void;
}

/** Export `mountWorkspace` from `/wasm/controller.js` to stage files before execution. */
export type MountWorkspace = (options: {
  fs: PyodideInterface["FS"];
  filename: string;
  data: unknown;
  /** Call on every workspace change, including writes during a save. */
  markDirty: () => void;
}) => Promise<{
  /** Return all changes since the last acknowledged capture. */
  capture(): unknown;
  /** Commit only the accepted capture. Keep subsequent writes pending. */
  acknowledge(): void;
  /** Read the live tree without changing the pending capture. */
  snapshot(): unknown;
}>;
