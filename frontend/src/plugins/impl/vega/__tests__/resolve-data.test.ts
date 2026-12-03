/* Copyright 2026 Marimo. All rights reserved. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { cellId } from "@/__tests__/branded";
import { hasRunAnyCellAtom } from "@/components/editor/cell/useRunCells";
import { userConfigAtom } from "@/core/config/config";
import { parseUserConfig } from "@/core/config/config-schema";
import { initialModeAtom } from "@/core/mode";
import {
  activeNotebookFrameAtom,
  activeNotebookReplicaAtom,
} from "@/core/session/active-notebook";
import { store } from "@/core/state/jotai";
import { Deferred } from "@/utils/Deferred";
import { createEmbedLoader, vegaLoadData, vegaLoader } from "../loader";
import { resolveVegaSpecData } from "../resolve-data";
import type { VegaLiteSpec } from "../types";

function asSpec(spec: unknown): VegaLiteSpec {
  return spec as VegaLiteSpec;
}

describe("resolveVegaSpecData", () => {
  afterEach(() => {
    vi.resetAllMocks();
  });

  it("returns the input spec if it is falsy", async () => {
    expect(await resolveVegaSpecData(null!)).toBeNull();
    expect(await resolveVegaSpecData(undefined!)).toBeUndefined();
  });

  it("returns the input spec if it has no data", async () => {
    const spec = asSpec({ someProperty: "value" });
    expect(await resolveVegaSpecData(spec)).toEqual(spec);
  });

  it("returns the input spec if the data does not contain a URL", async () => {
    const spec = asSpec({ data: { name: "dataset" } });
    expect(await resolveVegaSpecData(spec)).toEqual(spec);
  });

  it("returns the input spec if the URL in the data is invalid", async () => {
    const spec = asSpec({ data: { url: "invalidURL" } });
    vi.spyOn(vegaLoader, "load").mockRejectedValue(new Error("Invalid URL"));
    await expect(() => resolveVegaSpecData(spec)).rejects.toThrow(
      "Invalid URL",
    );
  });

  it("resolves the URL data and returns a new spec with the resolved data", async () => {
    const spec = asSpec({
      data: { url: "http://example.com/data", format: "json" },
    });
    const resolvedData = { some: "data" };
    vi.spyOn(vegaLoader, "load").mockResolvedValueOnce(resolvedData);

    const expected = {
      ...spec,
      data: {
        name: "/data",
      },
      datasets: {
        "/data": resolvedData,
      },
    } as unknown as VegaLiteSpec;

    await expect(resolveVegaSpecData(spec)).resolves.toEqual(expected);
    expect(vegaLoader.load).toHaveBeenCalledWith("http://example.com/data");
  });

  it("correctly resolves nested URL data in layers", async () => {
    const spec = asSpec({
      mark: "point",
      layer: [
        { data: { url: "http://example.com/data1", format: "json" } },
        { data: { url: "http://example.com/data2", format: "json" } },
      ],
    });
    const resolvedData1 = { some: "data1" };
    const resolvedData2 = { some: "data2" };
    vi.spyOn(vegaLoader, "load")
      .mockResolvedValueOnce(resolvedData1)
      .mockResolvedValueOnce(resolvedData2);

    const expected = {
      mark: "point",
      layer: [
        {
          data: { name: "/data1" },
        },
        {
          data: { name: "/data2" },
        },
      ],
      datasets: {
        "/data1": resolvedData1,
        "/data2": resolvedData2,
      },
    };

    await expect(resolveVegaSpecData(spec)).resolves.toEqual(expected);
    expect(vegaLoader.load).toHaveBeenCalledTimes(2);
  });

  it("correctly resolves nested URL data in hconcat and vconcat", async () => {
    const spec = asSpec({
      mark: "point",
      hconcat: [
        { data: { url: "http://example.com/data1", format: "json" } },
        { data: { url: "http://example.com/data2", format: "json" } },
      ],
      vconcat: [
        { data: { url: "http://example.com/data3", format: "json" } },
        { data: { url: "http://example.com/data4", format: "json" } },
      ],
    });
    const resolvedData1 = { some: "data1" };
    const resolvedData2 = { some: "data2" };
    const resolvedData3 = { some: "data3" };
    const resolvedData4 = { some: "data4" };
    vi.spyOn(vegaLoader, "load")
      .mockResolvedValueOnce(resolvedData1)
      .mockResolvedValueOnce(resolvedData2)
      .mockResolvedValueOnce(resolvedData3)
      .mockResolvedValueOnce(resolvedData4);

    const expected = {
      mark: "point",
      hconcat: [{ data: { name: "/data1" } }, { data: { name: "/data2" } }],
      vconcat: [{ data: { name: "/data3" } }, { data: { name: "/data4" } }],
      datasets: {
        "/data1": resolvedData1,
        "/data2": resolvedData2,
        "/data3": resolvedData3,
        "/data4": resolvedData4,
      },
    };

    await expect(resolveVegaSpecData(spec)).resolves.toEqual(expected);
    expect(vegaLoader.load).toHaveBeenCalledTimes(4);
  });

  it("correctly resolves nested URL data in spec property", async () => {
    const spec = asSpec({
      mark: "point",
      spec: { data: { url: "http://example.com/data", format: "json" } },
    });
    const resolvedData = { some: "data" };
    vi.spyOn(vegaLoader, "load").mockResolvedValueOnce(resolvedData);

    const expected = {
      mark: "point",
      spec: { data: { name: "/data" } },
      datasets: {
        "/data": resolvedData,
      },
    };

    await expect(resolveVegaSpecData(spec)).resolves.toEqual(expected);
    expect(vegaLoader.load).toHaveBeenCalledWith("http://example.com/data");
  });

  it("preserves existing datasets in the spec", async () => {
    const spec = asSpec({
      data: { url: "http://example.com/data", format: "json" },
      datasets: { existing: "dataset" },
    });
    const resolvedData = { some: "data" };
    vi.spyOn(vegaLoader, "load").mockResolvedValueOnce(resolvedData);

    const expected = {
      ...spec,
      data: { name: "/data" },
      datasets: {
        existing: "dataset",
        "/data": resolvedData,
      },
    };

    await expect(resolveVegaSpecData(spec)).resolves.toEqual(expected);
  });

  it("handles multiple data URLs with the same pathname", async () => {
    const spec = asSpec({
      layer: [
        { data: { url: "http://example.com/data", format: "json" } },
        { data: { url: "http://example.com/data", format: "json" } },
      ],
    });
    const resolvedData = { some: "data" };
    vi.spyOn(vegaLoader, "load").mockResolvedValue(resolvedData);

    const expected = {
      layer: [{ data: { name: "/data" } }, { data: { name: "/data" } }],
      datasets: {
        "/data": resolvedData,
      },
    };

    await expect(resolveVegaSpecData(spec)).resolves.toEqual(expected);
    // Loaded twice, but batching should lower-level
    expect(vegaLoader.load).toHaveBeenCalledTimes(2);
  });

  it("handles errors from vegaLoadData", async () => {
    const spec = asSpec({
      data: { url: "http://example.com/data", format: "json" },
    });
    vi.spyOn(vegaLoader, "load").mockRejectedValue(
      new Error("Failed to load data"),
    );

    await expect(resolveVegaSpecData(spec)).rejects.toThrow(
      "Failed to load data",
    );
  });

  it("handles different data formats", async () => {
    const spec = asSpec({
      data: { url: "http://example.com/data", format: "csv" },
    });
    const resolvedData = { some: "data" };
    vi.spyOn(vegaLoader, "load").mockResolvedValueOnce(resolvedData);

    const expected = {
      ...spec,
      data: { name: "/data" },
      datasets: {
        "/data": resolvedData,
      },
    };

    await expect(resolveVegaSpecData(spec)).resolves.toEqual(expected);
    expect(vegaLoader.load).toHaveBeenCalledWith("http://example.com/data");
  });

  it("returns the input spec if no datasets are resolved", async () => {
    const spec = asSpec({
      mark: "point",
      data: { name: "dataset" },
    });

    const result = await resolveVegaSpecData(spec);
    expect(result).toEqual(spec);
    expect(result).not.toHaveProperty("datasets");
  });
});

describe("data URLs before the notebook is trusted", () => {
  const download = "/api/files/download?path=/etc/passwd";
  const snapshotTrustState = () => ({
    userConfig: store.get(userConfigAtom),
    hasRunAnyCell: store.get(hasRunAnyCellAtom),
    initialMode: store.get(initialModeAtom),
  });
  let snapshot: ReturnType<typeof snapshotTrustState>;

  beforeEach(() => {
    snapshot = snapshotTrustState();
    const config = parseUserConfig({});
    store.set(userConfigAtom, {
      ...config,
      runtime: { ...config.runtime, auto_instantiate: false },
    });
    store.set(hasRunAnyCellAtom, false);
    store.set(initialModeAtom, "edit");
  });

  afterEach(() => {
    store.set(userConfigAtom, snapshot.userConfig);
    store.set(hasRunAnyCellAtom, snapshot.hasRunAnyCell);
    store.set(initialModeAtom, snapshot.initialMode);
    vi.resetAllMocks();
  });

  it.each([download, `${window.location.origin}${download}`])(
    "refuses to load %s",
    async (url) => {
      const load = vi.spyOn(vegaLoader, "load");
      await expect(
        resolveVegaSpecData(asSpec({ data: { url, format: { type: "csv" } } })),
      ).rejects.toThrow("Run the notebook to load data");
      expect(load).not.toHaveBeenCalled();
    },
  );

  it.each([
    "./@file/123-data.csv",
    "https://cdn.jsdelivr.net/npm/vega-datasets@2/data/cars.csv",
  ])("loads %s", async (url) => {
    const load = vi.spyOn(vegaLoader, "load").mockResolvedValue("a\n1");
    const result = await resolveVegaSpecData(
      asSpec({ data: { url, format: { type: "csv" } } }),
    );
    expect(load).toHaveBeenCalledOnce();
    expect(Object.values(result.datasets ?? {})).toEqual([[{ a: 1 }]]);
  });

  // `fetch` resolves these against the page, so they reach the server
  const serverUrls = [
    download,
    "http:/api/files/download?path=/etc/passwd",
    "http:api/files/download?path=/etc/passwd",
    "HTTP:/api/files/download?path=/etc/passwd",
    `//${window.location.host}/api/files/download?path=/etc/passwd`,
  ];
  const virtualFile = "./@file/123-data.csv";
  const virtualFileHref = new URL(virtualFile, document.baseURI).href;
  const dataflow = { context: "dataflow", response: "csv" } as const;

  it.each(serverUrls)("vegaLoadData refuses %s", async (url) => {
    const load = vi.spyOn(vegaLoader, "load");
    const fetch = vi.spyOn(globalThis, "fetch");
    await expect(vegaLoadData(url, { type: "csv" })).rejects.toThrow(
      "Run the notebook to load data",
    );
    await expect(vegaLoadData(url, { type: "arrow" })).rejects.toThrow(
      "Run the notebook to load data",
    );
    expect(load).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("vegaLoadData fetches the URL it checked", async () => {
    const load = vi.spyOn(vegaLoader, "load").mockResolvedValue("a\n1");
    await expect(vegaLoadData(virtualFile, { type: "csv" })).resolves.toEqual([
      { a: 1 },
    ]);
    expect(load).toHaveBeenCalledWith(virtualFileHref);

    const fetch = vi
      .spyOn(globalThis, "fetch")
      .mockRejectedValue(new Error("offline"));
    const arrowFile = "./@file/123-data.arrow";
    await expect(vegaLoadData(arrowFile, { type: "arrow" })).rejects.toThrow(
      "offline",
    );
    expect(fetch).toHaveBeenCalledWith(
      new URL(arrowFile, document.baseURI).href,
    );
  });

  it.each(serverUrls)("the embed loader refuses %s", async (url) => {
    const embedLoader = createEmbedLoader({});
    const http = vi.spyOn(embedLoader, "http").mockResolvedValue("a\n1");
    const file = vi.spyOn(embedLoader, "file").mockResolvedValue("a\n1");

    await expect(embedLoader.load(url)).rejects.toThrow(
      "Run the notebook to load data",
    );
    expect(http).not.toHaveBeenCalled();
    expect(file).not.toHaveBeenCalled();
  });

  // Vega fetches the `href` that `sanitize` returns
  it("the embed loader returns the URL it checked", async () => {
    const embedLoader = createEmbedLoader({});
    await expect(
      embedLoader.sanitize(virtualFile, dataflow),
    ).resolves.toMatchObject({
      href: virtualFileHref,
    });
  });

  it("the embed loader keeps the chart's loader options", async () => {
    const embedLoader = createEmbedLoader({
      usermeta: {
        embedOptions: { loader: { baseURL: "https://example.com/data/" } },
      },
    });
    await expect(
      embedLoader.sanitize("cars.csv", dataflow),
    ).resolves.toMatchObject({
      href: "https://example.com/data/cars.csv",
    });
  });

  it("the embed loader leaves link URLs to Vega", async () => {
    const embedLoader = createEmbedLoader({});
    await expect(
      embedLoader.sanitize("#details", { context: "href" }),
    ).resolves.toMatchObject({ href: "#details" });
    await expect(embedLoader.sanitize(download, dataflow)).rejects.toThrow(
      "Run the notebook to load data",
    );
  });

  it("refuses them for a restored output after another cell runs", async () => {
    const html = { mimetype: "text/html", data: "<p>out</p>" };
    MockExecutions.seed(store, [
      MockExecutions.shown("a", html, { run_id: null, runtime_id: null }),
      MockExecutions.shown("b", html),
    ]);
    store.set(hasRunAnyCellAtom, true);
    try {
      const load = vi.spyOn(vegaLoader, "load").mockResolvedValue("a\n1");
      const spec = asSpec({ data: { url: download, format: { type: "csv" } } });
      await expect(resolveVegaSpecData(spec, cellId("a"))).rejects.toThrow(
        "Run the notebook to load data",
      );
      await expect(
        createEmbedLoader({}, cellId("a")).load(download),
      ).rejects.toThrow("Run the notebook to load data");
      expect(load).not.toHaveBeenCalled();
      await expect(resolveVegaSpecData(spec, cellId("b"))).resolves.toEqual(
        expect.objectContaining({ datasets: expect.anything() }),
      );
    } finally {
      store.set(activeNotebookReplicaAtom, null);
      store.set(activeNotebookFrameAtom, null);
    }
  });

  it("keeps queued restored requests untrusted after their cell runs", async () => {
    const html = { mimetype: "text/html", data: "<p>out</p>" };
    const restored = MockExecutions.shown("a", html, {
      run_id: null,
      runtime_id: null,
    });
    MockExecutions.seed(store, [restored]);
    const pendingData = new Deferred<string>();
    const load = vi
      .spyOn(vegaLoader, "load")
      .mockReturnValue(pendingData.promise);
    const embedLoader = createEmbedLoader({}, cellId("a"));
    const spec = asSpec({
      layer: [
        ...Array.from({ length: 5 }, (_, i) => `./@file/${i}.csv`),
        download,
      ].map((url) => ({
        data: { url, format: { type: "csv" } },
        mark: "point",
      })),
    });
    try {
      const request = resolveVegaSpecData(spec, cellId("a"));
      await vi.waitFor(() => expect(load).toHaveBeenCalledTimes(5));

      const embeddedRequest = embedLoader.sanitize(download, dataflow);
      MockExecutions.seed(store, [restored, MockExecutions.shown("a", html)]);
      store.set(hasRunAnyCellAtom, true);
      pendingData.resolve("a\n1");

      await expect(embeddedRequest).rejects.toThrow(
        "Run the notebook to load data",
      );
      await expect(request).rejects.toThrow("Run the notebook to load data");
      expect(load).toHaveBeenCalledTimes(5);
      await expect(
        resolveVegaSpecData(
          asSpec({ data: { url: download, format: { type: "csv" } } }),
          cellId("a"),
        ),
      ).resolves.toMatchObject({
        datasets: { "/api/files/download": [{ a: 1 }] },
      });
    } finally {
      pendingData.resolve("a\n1");
      store.set(activeNotebookReplicaAtom, null);
      store.set(activeNotebookFrameAtom, null);
    }
  });
});
