/* Copyright 2026 Marimo. All rights reserved. */

import { atom, createStore } from "jotai";
import { describe, expect, it } from "vitest";
import { configurationRecord } from "@/__mocks__/configuration";
import type { ReplicaFrame } from "@/core/notebook/replica/frame";
import type { ConfigurationOutput } from "@marimo-team/client/protocol";
import { partial } from "@/__mocks__/partial";
import type { Document, NotebookReplica } from "@/core/notebook/replica";
import {
  activeNotebookReplicaAtom,
  activeNotebookFrameAtom,
} from "@/core/session/active-notebook";
import {
  appConfigAtom,
  pageAppConfigAtom,
  userConfigAtom,
  configOverridesAtom,
  pageNotebookConfigAtom,
} from "../config";
import { defaultUserConfig } from "../config-schema";

function document(app_config: Record<string, unknown>, version = 1): Document {
  return {
    revision: {
      notebook_id: "nb",
      order: [],
      app_config,
      etag: `etag-${version}`,
      saved_etag: null,
      order_etag: "order",
      app_config_etag: "config",
      version,
    },
    cells: new Map(),
  };
}

function connect(store: ReturnType<typeof createStore>, current: Document) {
  store.set(
    activeNotebookReplicaAtom,
    partial<NotebookReplica>({ shownDocumentAtom: atom(current) }, "replica"),
  );
}

describe("appConfigAtom", () => {
  it("adapts canonical preferences for the existing UI", () => {
    const store = createStore();
    const config = defaultUserConfig();
    config.display.notebook_width = "full";
    config.runtime.auto_download = ["html"];
    store.set(userConfigAtom, config);
    connect(store, document({ auto_download: ["markdown"] }));
    expect(store.get(appConfigAtom).width).toBe("full");
    store.set(userConfigAtom, {
      ...config,
      display: { ...config.display, notebook_width: "columns" },
    });
    expect(store.get(appConfigAtom).width).toBe("columns");
    expect(store.get(appConfigAtom).auto_download).toEqual(["html"]);
    connect(
      store,
      document({ width: "compact", auto_download: ["markdown"] }, 2),
    );
    expect(store.get(appConfigAtom).width).toBe("columns");
    store.set(configOverridesAtom, {
      runtime: { auto_download: ["markdown"] },
    });
    expect(store.get(appConfigAtom).auto_download).toEqual(["markdown"]);
  });
  it("uses the backend hierarchy until a fresh configuration event arrives", () => {
    const store = createStore();
    const page = defaultUserConfig();
    page.display.notebook_width = "full";
    store.set(pageNotebookConfigAtom, page);
    store.set(pageAppConfigAtom, { app_title: "Notebook" });
    expect(store.get(appConfigAtom).width).toBe("full");
    const live = defaultUserConfig();
    live.display.notebook_width = "compact";
    const configuration = atom<ConfigurationOutput | null>(
      configurationRecord(live),
    );
    store.set(
      activeNotebookFrameAtom,
      partial<ReplicaFrame>({ configurationAtom: configuration }, "frame"),
    );
    connect(store, document({ app_title: "Live notebook", width: "columns" }));
    expect(store.get(appConfigAtom).width).toBe("compact");
    expect(store.get(appConfigAtom).app_title).toBe("Live notebook");
    store.set(configuration, null);
    expect(store.get(appConfigAtom).width).toBe("full");
  });

  it("inherits settings that the notebook does not override", () => {
    const store = createStore();
    store.set(pageAppConfigAtom, { width: "full" });
    // The document carries only the options that differ from the defaults.
    connect(store, document({}));
    expect(store.get(appConfigAtom)).toEqual({
      width: "medium",
      auto_download: [],
      sql_output: "auto",
    });
  });

  it("keeps the same object while the record is unchanged", () => {
    const store = createStore();
    connect(store, document({ app_title: "Notebook" }, 1));
    const first = store.get(appConfigAtom);
    connect(store, document({ app_title: "Notebook" }, 2));
    expect(store.get(appConfigAtom)).toBe(first);
    connect(store, document({ app_title: "New title" }, 3));
    expect(store.get(appConfigAtom).app_title).toBe("New title");
  });
});
