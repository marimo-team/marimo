/* Copyright 2026 Marimo. All rights reserved. */
import type { PyodideInterface } from "pyodide";
import { afterEach, expect, it, vi } from "vitest";
import { WasmFileSystem } from "../worker/fs";
import { workspaceDirectoryForPage } from "../runtime-config";

afterEach(() => vi.unstubAllGlobals());

it.each(["https://notebook.example", "null"])(
  "mounts persistent storage only for a non-opaque origin: %s",
  (origin) => {
    vi.stubGlobal("origin", origin);
    const mount = vi.fn();
    const IDBFS = {};
    const pyodide = {
      FS: { mount, filesystems: { IDBFS } },
    } as unknown as PyodideInterface;
    WasmFileSystem.mountFS(pyodide);
    expect(mount.mock.calls).toEqual(
      origin === "null" ? [] : [[IDBFS, { root: "." }, "/marimo"]],
    );
  },
);

it("uses different persistent mounts for workspace-enabled pages on one origin", () => {
  vi.stubGlobal("origin", "https://notebooks.example");
  const mount = vi.fn();
  const IDBFS = {};
  const pyodide = {
    FS: { mount, filesystems: { IDBFS } },
  } as unknown as PyodideInterface;
  const first = workspaceDirectoryForPage("/first/index.html");
  const second = workspaceDirectoryForPage("/second/index.html");
  expect(first).not.toBe(second);
  expect(first).not.toBe(WasmFileSystem.HOME_DIR);

  WasmFileSystem.mountFS(pyodide, first);
  WasmFileSystem.mountFS(pyodide, second);
  expect(mount.mock.calls).toEqual([
    [IDBFS, { root: "." }, first],
    [IDBFS, { root: "." }, second],
  ]);
});

it("loads and reads saved notebook code only from the scoped directory", () => {
  const workspaceDirectory = workspaceDirectoryForPage("/published/index.html");
  const mirror = WasmFileSystem.notebookMirrorPath(workspaceDirectory);
  const filename = `${workspaceDirectory}/notebook.py`;
  const readFile = vi.fn((path: string) => {
    if (path === mirror) {
      return new TextEncoder().encode("scoped notebook source");
    }
    throw new Error("missing file");
  });
  const writeFile = vi.fn();
  const pyodide = {
    FS: { readFile, writeFile },
  } as unknown as PyodideInterface;

  expect(
    WasmFileSystem.initNotebookCode({
      pyodide,
      workspaceDirectory,
      filename: "notebook.py",
      code: "published source",
    }),
  ).toEqual({ filename, code: "scoped notebook source" });
  expect(writeFile).toHaveBeenCalledExactlyOnceWith(
    filename,
    "scoped notebook source",
  );
  expect(WasmFileSystem.readNotebook(pyodide, workspaceDirectory)).toBe(
    "scoped notebook source",
  );
  expect(readFile.mock.calls).toEqual([[filename], [mirror], [mirror]]);
});
