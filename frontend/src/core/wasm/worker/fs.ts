/* Copyright 2026 Marimo. All rights reserved. */
import type { PyodideInterface } from "pyodide";
import { decodeUtf8 } from "@/utils/strings";
import { getFS } from "./getFS";

const NOTEBOOK_FILENAME = "notebook.py";
const HOME_DIR = "/marimo";
const WORKSPACE_NOTEBOOK_MIRROR = ".marimo-saved-notebook.py";

function notebookPath(directory = HOME_DIR): string {
  return `${directory}/${NOTEBOOK_FILENAME}`;
}

function readFileIfExists(
  pyodide: PyodideInterface,
  path: string,
): string | null {
  try {
    return decodeUtf8(getFS(pyodide).readFile(path));
  } catch {
    return null;
  }
}

export const WasmFileSystem = {
  NOTEBOOK_FILENAME,
  HOME_DIR,
  notebookMirrorPath: (workspaceDirectory: string) =>
    `${workspaceDirectory}/${WORKSPACE_NOTEBOOK_MIRROR}`,
  createHomeDir: (pyodide: PyodideInterface, directory = HOME_DIR) => {
    // Create and change to the home directory
    const FS = getFS(pyodide);
    try {
      FS.mkdirTree(directory);
    } catch {
      // Ignore if the directory already exists
    }
    FS.chdir(directory);
  },
  mountFS: (pyodide: PyodideInterface, directory = HOME_DIR) => {
    // Opaque origins (single-file exports) use the in-memory filesystem.
    if (globalThis.origin === "null") {
      return;
    }
    const FS = getFS(pyodide);
    // Mount the filesystem
    FS.mount(pyodide.FS.filesystems.IDBFS, { root: "." }, directory);
  },
  populateFilesToMemory: async (pyodide: PyodideInterface) => {
    await syncFileSystem(pyodide, true);
  },
  persistFilesToRemote: async (pyodide: PyodideInterface) => {
    await syncFileSystem(pyodide, false);
  },
  readNotebook: (pyodide: PyodideInterface, directory?: string) => {
    const mirror = directory
      ? readFileIfExists(pyodide, WasmFileSystem.notebookMirrorPath(directory))
      : null;
    return (
      mirror ?? decodeUtf8(getFS(pyodide).readFile(notebookPath(directory)))
    );
  },
  initNotebookCode: (opts: {
    pyodide: PyodideInterface;
    code: string;
    filename: string | null;
    workspaceDirectory?: string;
  }): { code: string; filename: string } => {
    const { pyodide, filename, code, workspaceDirectory } = opts;
    const FS = getFS(pyodide);

    const defaultFilename = workspaceDirectory
      ? notebookPath(workspaceDirectory)
      : NOTEBOOK_FILENAME;
    const existingFilename = workspaceDirectory
      ? `${workspaceDirectory}/${filename?.split("/").at(-1) || NOTEBOOK_FILENAME}`
      : filename;

    // If there is a filename, read the file if it exists
    // We don't want to change the contents of the file if it already exists
    if (existingFilename && existingFilename !== NOTEBOOK_FILENAME) {
      const existingContent = readFileIfExists(pyodide, existingFilename);
      if (existingContent) {
        return {
          code: existingContent,
          filename: existingFilename,
        };
      }
    }

    // If there is no filename, write the code to the last used file
    const initialCode = workspaceDirectory
      ? (readFileIfExists(
          pyodide,
          WasmFileSystem.notebookMirrorPath(workspaceDirectory),
        ) ?? code)
      : code;
    FS.writeFile(defaultFilename, initialCode);
    return {
      code: initialCode,
      filename: defaultFilename,
    };
  },
};

function syncFileSystem(
  pyodide: PyodideInterface,
  populate: boolean,
): Promise<void> {
  // Sync the filesystem. This brings IndexedDBFS up to date with the in-memory filesystem
  // `true` when starting up, `false` when shutting down
  return new Promise<void>((resolve, reject) => {
    getFS(pyodide).syncfs(populate, (err: unknown) => {
      if (err instanceof Error) {
        reject(err);
        return;
      }
      resolve();
    });
  });
}
