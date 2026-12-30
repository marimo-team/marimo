/* Copyright 2026 Marimo. All rights reserved. */

import type { PreviewHost } from "@/core/session/deferred-preview";
import { mount } from "@/mount";

declare global {
  interface Window {
    __MARIMO_MOUNT_CONFIG__: unknown;
    __MARIMO_DEFERRED__?: PreviewHost;
  }
}

// oxlint-disable-next-line ssr-friendly/no-dom-globals-in-module-scope
const el = document.getElementById("root");
if (el) {
  if (!window.__MARIMO_MOUNT_CONFIG__) {
    throw new Error("[marimo] mount config not found");
  }
  mount(window.__MARIMO_MOUNT_CONFIG__, el, window.__MARIMO_DEFERRED__);
} else {
  throw new Error("[marimo] root element not found");
}
