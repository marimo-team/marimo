/* Copyright 2026 Marimo. All rights reserved. */

import type { PyodideInterface } from "pyodide";
import type { MountWorkspace, WasmSnapshot } from "../host";
import { WasmFileSystem } from "./fs";

export async function mountHostedNotebook(
  pyodide: PyodideInterface,
  initial: WasmSnapshot,
  mount: MountWorkspace | undefined,
  dirty: (value: boolean) => void,
) {
  const { filename, contents, workspace } = initial;
  if (
    filename.includes("\\") ||
    filename.includes("\0") ||
    filename.split("/").some((part) => !part || part === "." || part === "..")
  ) {
    throw new Error("Expected a relative notebook filename");
  }
  WasmFileSystem.createHomeDir(pyodide);
  const fs = pyodide.FS;
  const path = `${WasmFileSystem.HOME_DIR}/${filename}`;
  let generation = 0;
  let files: Awaited<ReturnType<MountWorkspace>> | undefined;
  if (workspace !== undefined) {
    files = await mount?.({
      fs,
      filename,
      data: workspace,
      markDirty() {
        generation++;
        dirty(true);
      },
    });
    if (!files) {
      throw new Error("The WASM controller cannot mount this workspace");
    }
  }
  fs.mkdirTree(path.slice(0, path.lastIndexOf("/")));
  fs.writeFile(path, contents);

  return {
    path,
    async persist(
      contents: string,
      write: (snapshot: WasmSnapshot) => Promise<unknown>,
    ) {
      // Python can change directories and write files while the host is saving.
      fs.writeFile(path, contents);
      const captured = generation;
      await write({ filename, contents, workspace: files?.capture() });
      files?.acknowledge();
      if (captured === generation) {
        dirty(false);
      }
    },
    snapshot(contents: string): WasmSnapshot {
      return { filename, contents, workspace: files?.snapshot() };
    },
  };
}
