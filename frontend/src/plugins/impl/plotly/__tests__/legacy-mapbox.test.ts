/* Copyright 2026 Marimo. All rights reserved. */

import { describe, expect, it } from "vitest";
import { migrateLegacyMapbox } from "../legacy-mapbox";

describe("migrateLegacyMapbox", () => {
  it.each([
    ["scattermapbox", "scattermap"],
    ["choroplethmapbox", "choroplethmap"],
    ["densitymapbox", "densitymap"],
  ])("renames %s traces to %s", (legacy, modern) => {
    const figure = migrateLegacyMapbox({
      data: [{ type: legacy, lat: [1], lon: [2] }],
      layout: {},
    });

    expect(figure.data).toEqual([{ type: modern, lat: [1], lon: [2] }]);
  });

  it("moves the mapbox layout and trace subplots to map, dropping the access token", () => {
    const figure = migrateLegacyMapbox({
      data: [
        { type: "scattermapbox", subplot: "mapbox" },
        { type: "scattermapbox", subplot: "mapbox2" },
      ],
      layout: {
        title: { text: "t" },
        mapbox: { style: "open-street-map", zoom: 3, accesstoken: "secret" },
        mapbox2: { center: { lat: 1, lon: 2 } },
      },
    });

    expect(figure.data).toEqual([
      { type: "scattermap", subplot: "map" },
      { type: "scattermap", subplot: "map2" },
    ]);
    expect(figure.layout).toEqual({
      title: { text: "t" },
      map: { style: "open-street-map", zoom: 3 },
      map2: { center: { lat: 1, lon: 2 } },
    });
  });

  it("migrates traces inside animation frames", () => {
    const figure = migrateLegacyMapbox({
      data: [],
      layout: {},
      frames: [{ name: "f0", data: [{ type: "scattermapbox" }] }],
    });

    expect(figure.frames).toEqual([
      { name: "f0", data: [{ type: "scattermap" }] },
    ]);
  });

  it("migrates mapbox keypaths in updatemenus and slider args", () => {
    const figure = migrateLegacyMapbox({
      data: [],
      layout: {
        updatemenus: [
          {
            buttons: [
              {
                label: "dark",
                method: "relayout",
                args: ["mapbox.style", "dark"],
              },
              {
                label: "zoom",
                method: "relayout",
                args: [{ "mapbox2.zoom": 3 }],
              },
              { label: "size", method: "restyle", args: ["marker.size", [10]] },
            ],
          },
        ],
        sliders: [
          { steps: [{ method: "relayout", args: ["mapbox.center.lat", 1] }] },
        ],
      },
    });

    expect(figure.layout).toEqual({
      updatemenus: [
        {
          buttons: [
            { label: "dark", method: "relayout", args: ["map.style", "dark"] },
            { label: "zoom", method: "relayout", args: [{ "map2.zoom": 3 }] },
            { label: "size", method: "restyle", args: ["marker.size", [10]] },
          ],
        },
      ],
      sliders: [
        { steps: [{ method: "relayout", args: ["map.center.lat", 1] }] },
      ],
    });
  });

  it("does not treat inherited object keys as legacy trace types", () => {
    const figure = migrateLegacyMapbox({
      data: [{ type: "constructor" }],
      layout: {},
    });

    expect(figure.data).toEqual([{ type: "constructor" }]);
  });

  it("does not mutate its input", () => {
    const original = {
      data: [{ type: "scattermapbox", subplot: "mapbox" }],
      layout: { mapbox: { accesstoken: "secret" } },
      frames: null,
    };
    const snapshot = structuredClone(original);

    migrateLegacyMapbox(original);

    expect(original).toEqual(snapshot);
  });

  it("leaves figures without legacy map traces untouched", () => {
    const original = {
      data: [
        { type: "scatter", x: [1], y: [2] },
        { type: "scattermap", subplot: "map", lat: [1], lon: [2] },
      ],
      layout: { map: { zoom: 2 }, xaxis: { title: "x" } },
    };

    expect(migrateLegacyMapbox(original)).toEqual(original);
  });
});
