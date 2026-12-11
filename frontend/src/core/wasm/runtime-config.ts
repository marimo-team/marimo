/* Copyright 2026 Marimo. All rights reserved. */

import { getMarimoVersion } from "@/core/meta/globals";
import { atom } from "jotai";
import { store } from "../state/jotai";

export const wasmWorkspaceDirectoryAtom = atom<string | undefined>(undefined);

export function workspaceDirectoryForPage(pathname: string): string {
  return `/marimo-workspaces/page-${encodeURIComponent(pathname)}`;
}

export interface WasmRuntimeConfig {
  version: string;
  pyodideIndexUrl?: string;
  pyodideLockfileUrl?: string;
  pypiIndexUrl?: string;
  workspaceDirectory?: string;
}

export function getWasmRuntimeConfig(): WasmRuntimeConfig {
  const element = document.querySelector<HTMLElement>("marimo-wasm");
  const resolve = (url: string | undefined) => {
    try {
      return url ? new URL(url, document.baseURI).href : undefined;
    } catch {
      return undefined;
    }
  };
  return {
    version: getMarimoVersion(),
    workspaceDirectory: store.get(wasmWorkspaceDirectoryAtom),
    pyodideIndexUrl: resolve(element?.dataset.pyodideIndexUrl),
    pyodideLockfileUrl: resolve(element?.dataset.pyodideLockfileUrl),
    // URL serialization escapes the placeholder understood by micropip.
    pypiIndexUrl: resolve(element?.dataset.pypiIndexUrl)?.replaceAll(
      "%7Bpackage_name%7D",
      "{package_name}",
    ),
  };
}
