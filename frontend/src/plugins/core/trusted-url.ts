/* Copyright 2026 Marimo. All rights reserved. */

import { hasRunAnyCellAtom } from "@/components/editor/cell/useRunCells";
import type { CellId } from "@/core/cells/ids";
import {
  anyCellShowsRestoredOutputAtom,
  cellShowsRestoredOutputAtom,
} from "@/core/executions";
import { getRuntimeManager } from "@/core/runtime/config";
import {
  hasTrustedExportContext,
  hasTrustedNotebookContext,
} from "@/core/static/export-context";
import { store } from "@/core/state/jotai";

/**
 * Whether a URL can be trusted to point at a marimo-served virtual file.
 *
 * Plugins that load remote scripts or stylesheets (e.g. MplInteractive, Panel)
 * must call this before turning a plugin-supplied URL into a `<script src>` or
 * `<link href>`. The backend normally serializes these URLs as virtual file
 * paths of the form `./@file/<byte_length>-<filename>` (see
 * `VirtualFile.create_and_register`). Accepting anything else would let a
 * maliciously crafted `<marimo-*>` element embedded in markdown load
 * attacker-controlled JavaScript at same origin, since the HTML sanitizer
 * lets arbitrary marimo custom elements and attributes through.
 *
 * Some runtimes (WASM, VS Code, and trusted exported notebook contexts such as
 * Quarto islands) have no backend to serve virtual files, so `VirtualFile`
 * falls back to inline base64 data URLs (see `virtual_file.py`).
 * We accept those only once the user has explicitly run a cell in the current
 * notebook, or when a first-party export script has installed a trusted
 * notebook export context. Both cases already imply trust in notebook-authored
 * code, so loading the matching data URL is not a new attack surface.
 */
export function isTrustedVirtualFileUrl(
  url: unknown,
  cellId: CellId | null = null,
): url is string {
  if (typeof url !== "string" || url.length === 0) {
    return false;
  }
  if (/^(\.?\/)?@file\/[^?#]+$/.test(url)) {
    return true;
  }
  if (isSafeDataUrl(url, cellId)) {
    return true;
  }
  return false;
}

/**
 * The URL a plugin may fetch data (e.g. a Vega `data.url`) from, or `null` if
 * it may not. Callers must fetch the returned URL, not the original string.
 *
 * Before the notebook is trusted, outputs on screen may come from a session
 * cache, and the HTML sanitizer lets `<marimo-*>` elements through, so their
 * URLs are untrusted. A same-origin URL could read marimo's authenticated API
 * (e.g. `/api/files/download`), so until then the only marimo server URLs
 * allowed are virtual files. Other origins and inline `data:`/`blob:` URLs
 * cannot reach the server. The check compares origins, so loopback aliases of
 * the server (`127.0.0.1` vs `localhost`, `[::1]`) count as other origins;
 * the browser sends no cookies with those requests, so they are
 * unauthenticated.
 *
 * Before trust, the result is the absolute `href` of `url` resolved against
 * the runtime URL, so the URL that is checked is the URL that is fetched
 * (e.g. `http:/api/...` resolves against the server, not to host `api`).
 * `cellId` is the cell whose output asks, null when unknown (see
 * `hasTrustedNotebookContext`).
 */
export function resolveTrustedDataFetchUrl(
  url: string,
  cellId: CellId | null = null,
  trusted = hasTrustedNotebookContext(cellId),
): string | null {
  if (trusted) {
    return url;
  }
  let resolved: URL;
  try {
    resolved = resolveAgainstRuntime(url);
  } catch {
    return null;
  }
  if (resolved.protocol === "data:" || resolved.protocol === "blob:") {
    return resolved.href;
  }
  if (resolved.protocol !== "http:" && resolved.protocol !== "https:") {
    return null;
  }
  const virtualFileRoot = resolveAgainstRuntime("./@file/");
  if (resolved.origin === virtualFileRoot.origin) {
    return resolved.pathname.startsWith(virtualFileRoot.pathname)
      ? resolved.href
      : null;
  }
  return resolved.origin === window.location.origin ? null : resolved.href;
}

/**
 * Unlike `asRemoteURL`, always resolves with the runtime URL as the base, the
 * way `fetch` resolves with the page URL as the base.
 */
function resolveAgainstRuntime(url: string): URL {
  const base = getRuntimeManager()
    .httpURL.toString()
    .replace(/^blob:/, "");
  return new URL(url, base);
}

/**
 * Intentionally narrower than `hasTrustedNotebookContext` in
 * `@/core/static/export-context`: `auto_instantiate` and `read` mode are
 * deliberately excluded here. Both can be triggered by DOM-observable page
 * shape, and accepting inline base64 `data:` JS/CSS payloads on their
 * strength would let a hostile notebook page smuggle attacker-controlled
 * script into the same origin. Keep this gate tied only to "user actively
 * ran a cell" or "first-party exporter installed a trusted runtime marker".
 * A run does not vouch for outputs restored from the session file, and the
 * callers do not know their cell, so none may be on the page.
 */
function hasNotebookTrustedDataUrlContext(cellId: CellId | null): boolean {
  return (
    (store.get(hasRunAnyCellAtom) &&
      !store.get(
        cellId === null
          ? anyCellShowsRestoredOutputAtom
          : cellShowsRestoredOutputAtom(cellId),
      )) ||
    hasTrustedExportContext()
  );
}

/**
 * Safe data URL formats: JS/CSS inlined as base64. Non-base64 data URLs and
 * other MIME types (HTML, SVG, octet-stream, etc.) are refused because they
 * broaden the surface for attacker-controlled inline content.
 */
function isSafeDataUrl(url: string, cellId: CellId | null): boolean {
  const isSafeKind =
    url.startsWith("data:text/javascript;base64,") ||
    url.startsWith("data:application/javascript;base64,") ||
    url.startsWith("data:text/css;base64,");
  if (!isSafeKind) {
    return false;
  }
  return hasNotebookTrustedDataUrlContext(cellId);
}
