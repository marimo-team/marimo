/* Copyright 2026 Marimo. All rights reserved. */

import type { PyodideInterface } from "pyodide";

export interface WasmSnapshot {
  /** Relative to /marimo. */
  filename: string;
  contents: string;
  /** Structured-cloneable data shared only between the host and its workspace adapter. */
  workspace?: unknown;
}

export interface WasmEditor {
  flush(): Promise<void>;
  snapshot(): Promise<WasmSnapshot>;
}

export interface WasmHost {
  /** Passed to mountWorkspace in the execution worker before loading the notebook. */
  workspace?: unknown;
  /** Resolve only after storage accepts the snapshot. Rejection leaves the document dirty. */
  persist(snapshot: WasmSnapshot): Promise<void>;
  connect?(editor: WasmEditor): (() => void) | undefined;
  onDirtyChange?(dirty: boolean): void;
}

/** Optional export of /wasm/controller.js, running in the execution worker. */
export type MountWorkspace = (options: {
  fs: PyodideInterface["FS"];
  filename: string;
  data: unknown;
  markDirty: () => void;
}) => Promise<{
  capture(): unknown;
  acknowledge(): void;
  /** Read the live tree without advancing the last acknowledged capture. */
  snapshot(): unknown;
}>;
