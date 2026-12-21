/* Copyright 2026 Marimo. All rights reserved. */
import { act, cleanup, render } from "@testing-library/react";
import { Provider } from "jotai";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { LazyVegaEmbed } from "@/components/charts/lazy";
import { userConfigAtom } from "@/core/config/config";
import { parseUserConfig } from "@/core/config/config-schema";
import { cellId } from "@/__tests__/branded";
import { initialModeAtom } from "@/core/mode";
import {
  activeNotebookFrameAtom,
  activeNotebookReplicaAtom,
} from "@/core/session/active-notebook";
import { store } from "@/core/state/jotai";
import { hasRunAnyCellAtom } from "../cell/useRunCells";
import { OutputArea } from "../Output";

vi.mock("@/components/charts/lazy", () => ({
  LazyVegaEmbed: vi.fn(() => null),
}));

beforeEach(() => {
  const config = parseUserConfig({});
  store.set(userConfigAtom, {
    ...config,
    runtime: { ...config.runtime, auto_instantiate: false },
  });
  store.set(initialModeAtom, "edit");
  store.set(hasRunAnyCellAtom, true);
});

afterEach(() => {
  cleanup();
  store.set(activeNotebookReplicaAtom, null);
  store.set(activeNotebookFrameAtom, null);
  store.set(hasRunAnyCellAtom, false);
  vi.clearAllMocks();
});

it("gates a raw Vega spec's data URL until its own cell runs", async () => {
  const cached = MockExecutions.shown(
    "a",
    { mimetype: "text/plain", data: "cached" },
    { runtime_id: null, run_id: null },
  );
  MockExecutions.seed(store, [cached, MockExecutions.completed("b")]);
  const spec = { data: { url: "/api/private-data" }, mark: "point" };
  render(
    <Provider store={store}>
      <OutputArea
        cellId={cellId("a")}
        output={{
          channel: "output",
          mimetype: "application/vnd.marimo+mimebundle",
          data: { "application/vnd.vegalite.v5+json": spec },
          timestamp: 0,
        }}
        stale={false}
        loading={false}
        allowExpand={false}
      />
    </Provider>,
  );
  const loader = vi.mocked(LazyVegaEmbed).mock.calls.at(-1)?.[0]
    .options?.loader;
  if (!loader || !("sanitize" in loader)) {
    throw new Error("Missing Vega loader");
  }
  const options = { context: "dataflow", response: "json" } as const;
  await expect(loader.sanitize(spec.data.url, options)).rejects.toThrow(
    "Run the notebook",
  );

  act(() => {
    MockExecutions.seed(store, [
      MockExecutions.shown("a", { mimetype: "text/plain", data: "live" }),
      MockExecutions.completed("b"),
    ]);
  });
  await expect(loader.sanitize(spec.data.url, options)).resolves.toMatchObject({
    href: spec.data.url,
  });
});
