/* Copyright 2026 Marimo. All rights reserved. */
import type { ExtractAtomValue } from "jotai";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { hasRunAnyCellAtom } from "@/components/editor/cell/useRunCells";
import { userConfigAtom } from "@/core/config/config";
import { parseUserConfig } from "@/core/config/config-schema";
import { initialModeAtom } from "@/core/mode";
import { store } from "@/core/state/jotai";
import { Logger } from "@/utils/Logger";
import {
  ensurePanelExtension,
  loadPanelExtension,
  resetPanelExtensionsForTesting,
} from "../PanelPlugin";

/**
 * Force the "no notebook trust" branch so the `data:` URL rejection below
 * actually exercises the untrusted path. Positive export-context trust is
 * covered centrally in trusted-url.test.ts.
 */
function clearTrustSignals() {
  store.set(hasRunAnyCellAtom, false);
  const cleared = parseUserConfig({});
  store.set(userConfigAtom, {
    ...cleared,
    runtime: { ...cleared.runtime, auto_instantiate: false },
  });
  store.set(initialModeAtom, "edit");
}

describe("loadPanelExtension", () => {
  let previousConfig: ExtractAtomValue<typeof userConfigAtom>;
  let previousMode: ExtractAtomValue<typeof initialModeAtom>;
  let previousHasRunAnyCell: ExtractAtomValue<typeof hasRunAnyCellAtom>;

  beforeEach(() => {
    previousConfig = store.get(userConfigAtom);
    previousMode = store.get(initialModeAtom);
    previousHasRunAnyCell = store.get(hasRunAnyCellAtom);
    clearTrustSignals();
    for (const el of document.head.querySelectorAll("script")) {
      el.remove();
    }
  });

  afterEach(() => {
    vi.restoreAllMocks();
    store.set(userConfigAtom, previousConfig);
    store.set(initialModeAtom, previousMode);
    store.set(hasRunAnyCellAtom, previousHasRunAnyCell);
  });

  it("does nothing for null URL", async () => {
    const appendSpy = vi.spyOn(document.head, "append");
    await expect(loadPanelExtension(null)).resolves.toBeUndefined();
    expect(appendSpy).not.toHaveBeenCalled();
  });

  it("refuses to load the PoC attack URL", async () => {
    const appendSpy = vi.spyOn(document.head, "append");
    const loggerSpy = vi.spyOn(Logger, "error").mockImplementation(() => {});

    await expect(
      loadPanelExtension("http://127.0.0.1:8820/poc.js"),
    ).rejects.toThrow("untrusted");

    expect(appendSpy).not.toHaveBeenCalled();
    expect(loggerSpy).toHaveBeenCalledWith(
      expect.stringContaining("untrusted"),
    );
  });

  it.each([
    "https://evil.example.com/x.js",
    "//evil.example.com/x.js",
    // Data URL is rejected only in an untrusted context — the WASM fallback
    // legitimately produces these, so trusted-url.test.ts covers the
    // positive path when a notebook trust signal is set.
    "data:text/javascript;base64,YWxlcnQoMSk=",
    "javascript:alert(1)",
    "./@file/x.js#http://evil.com",
  ])("refuses to load %s", async (url) => {
    const appendSpy = vi.spyOn(document.head, "append");
    vi.spyOn(Logger, "error").mockImplementation(() => {});

    await expect(loadPanelExtension(url)).rejects.toThrow("untrusted");
    expect(appendSpy).not.toHaveBeenCalled();
  });

  it("appends a <script src> for a trusted virtual file URL", () => {
    void loadPanelExtension("./@file/42-bokeh.js");

    const script = document.head.querySelector("script");
    expect(script).not.toBeNull();
    expect(script?.src).toContain("@file/42-bokeh.js");
    // Must NOT populate innerHTML — that was the original vulnerability sink.
    expect(script?.innerHTML).toBe("");
  });
});

describe("ensurePanelExtension", () => {
  function scripts(): string[] {
    return [...document.head.querySelectorAll("script")].map((el) =>
      el.getAttribute("src"),
    ) as string[];
  }

  function loadScripts() {
    for (const el of document.head.querySelectorAll("script")) {
      if (!el.dataset.loaded) {
        el.dataset.loaded = "true";
        el.dispatchEvent(new Event("load"));
      }
    }
  }

  beforeEach(() => {
    resetPanelExtensionsForTesting();
    for (const el of document.head.querySelectorAll("script")) {
      el.remove();
    }
    // @ts-expect-error not loaded yet
    window.Bokeh = undefined;
    window.__panel_bootstrap__ = undefined;
  });

  afterEach(() => {
    // @ts-expect-error reset
    window.Bokeh = undefined;
  });

  it("loads the bundle once for outputs sharing it", async () => {
    const first = ensurePanelExtension("./@file/1-full.js", "./@file/1-re.js");
    const second = ensurePanelExtension("./@file/1-full.js", "./@file/1-re.js");
    expect(scripts()).toEqual(["./@file/1-full.js"]);

    // @ts-expect-error minimal stub
    window.Bokeh = {};
    loadScripts();
    await Promise.all([first, second]);
    expect(scripts()).toEqual(["./@file/1-full.js"]);
  });

  it("loads only the reload bundle for a new set of extensions", async () => {
    const first = ensurePanelExtension("./@file/1-full.js", "./@file/1-re.js");
    const second = ensurePanelExtension("./@file/2-full.js", "./@file/2-re.js");
    // The reload bundle waits for BokehJS to be bootstrapped
    expect(scripts()).toEqual(["./@file/1-full.js"]);

    // @ts-expect-error minimal stub
    window.Bokeh = {};
    loadScripts();
    await first;
    await vi.waitFor(() =>
      expect(scripts()).toEqual(["./@file/1-full.js", "./@file/2-re.js"]),
    );
    loadScripts();
    await second;
  });

  it("waits for Panel's bootstrap before resolving", async () => {
    let finish: () => void = () => undefined;
    const promise = ensurePanelExtension("./@file/1-full.js", null);
    // @ts-expect-error minimal stub
    window.Bokeh = {};
    window.__panel_bootstrap__ = new Promise<void>((resolve) => {
      finish = resolve;
    });
    loadScripts();

    let resolved = false;
    void promise.then(() => {
      resolved = true;
    });
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(resolved).toBe(false);
    finish();
    await promise;
  });
});
