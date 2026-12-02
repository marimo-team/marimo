/* Copyright 2026 Marimo. All rights reserved. */

// plotly.js 4 removed the Mapbox GL traces. plotly.py <= 6 still emits them
// (deprecated), and their MapLibre-based replacements share the same schema,
// so we rewrite legacy figures instead of rendering a blank plot.

type Spec = Record<string, unknown>;

const LEGACY_TRACE_TYPES = new Map([
  ["scattermapbox", "scattermap"],
  ["choroplethmapbox", "choroplethmap"],
  ["densitymapbox", "densitymap"],
]);

// "mapbox", "mapbox2", ... -> "map", "map2", ...
const LEGACY_SUBPLOT_ID = /^mapbox(\d*)$/;
// "mapbox.style", "mapbox2.zoom", ... -> "map.style", "map2.zoom", ...
const LEGACY_KEYPATH = /^mapbox(\d*)(?=\.)/;

function toModernSubplotId(id: string): string {
  return id.replace(LEGACY_SUBPLOT_ID, "map$1");
}

function toModernKeypath(keypath: string): string {
  return keypath.replace(LEGACY_KEYPATH, "map$1");
}

function isSpec(value: unknown): value is Spec {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function mapItems(items: unknown, migrate: (item: unknown) => unknown) {
  return Array.isArray(items) ? items.map(migrate) : items;
}

function migrateTrace(trace: unknown): unknown {
  if (!isSpec(trace)) {
    return trace;
  }
  const { type, subplot, ...rest } = trace;
  return {
    ...rest,
    ...(typeof type === "string" && {
      type: LEGACY_TRACE_TYPES.get(type) ?? type,
    }),
    ...(typeof subplot === "string" && {
      subplot: toModernSubplotId(subplot),
    }),
  };
}

// Button and slider args are relayout/restyle arguments, e.g. the commonly
// used style switcher `["mapbox.style", "dark"]` or `[{ "mapbox.zoom": 3 }]`
function migrateArgs(args: unknown): unknown {
  return mapItems(args, (arg) => {
    if (typeof arg === "string") {
      return toModernKeypath(arg);
    }
    if (isSpec(arg)) {
      return Object.fromEntries(
        Object.entries(arg).map(([key, value]) => [
          toModernKeypath(key),
          value,
        ]),
      );
    }
    return arg;
  });
}

function migrateControl(control: unknown): unknown {
  return isSpec(control)
    ? { ...control, args: migrateArgs(control.args) }
    : control;
}

function migrateUpdateMenu(menu: unknown): unknown {
  return isSpec(menu)
    ? { ...menu, buttons: mapItems(menu.buttons, migrateControl) }
    : menu;
}

function migrateSlider(slider: unknown): unknown {
  return isSpec(slider)
    ? { ...slider, steps: mapItems(slider.steps, migrateControl) }
    : slider;
}

function migrateLayout(layout: unknown): unknown {
  if (!isSpec(layout)) {
    return layout;
  }
  const migrated: Spec = {};
  for (const [key, value] of Object.entries(layout)) {
    if (!LEGACY_SUBPLOT_ID.test(key) || !isSpec(value)) {
      migrated[key] = value;
      continue;
    }
    // The access token is meaningless for MapLibre
    const { accesstoken: _accesstoken, ...subplot } = value;
    migrated[toModernSubplotId(key)] = subplot;
  }
  return {
    ...migrated,
    ...("updatemenus" in migrated && {
      updatemenus: mapItems(migrated.updatemenus, migrateUpdateMenu),
    }),
    ...("sliders" in migrated && {
      sliders: mapItems(migrated.sliders, migrateSlider),
    }),
  };
}

function migrateFrame(frame: unknown): unknown {
  return isSpec(frame)
    ? { ...frame, data: mapItems(frame.data, migrateTrace) }
    : frame;
}

/** Rewrites `scattermapbox`-style figures to their `scattermap` equivalents. */
export function migrateLegacyMapbox(figure: Spec): Spec {
  return {
    ...figure,
    data: mapItems(figure.data, migrateTrace),
    layout: migrateLayout(figure.layout),
    ...("frames" in figure && {
      frames: mapItems(figure.frames, migrateFrame),
    }),
  };
}
