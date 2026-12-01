/* Copyright 2026 Marimo. All rights reserved. */

// plotly.js 4 removed the Mapbox GL traces. plotly.py <= 6 still emits them
// (deprecated), and their MapLibre-based replacements share the same schema,
// so we rewrite legacy figures instead of rendering a blank plot.

type Spec = Record<string, unknown>;

const LEGACY_TRACE_TYPES: Record<string, string> = {
  scattermapbox: "scattermap",
  choroplethmapbox: "choroplethmap",
  densitymapbox: "densitymap",
};

// "mapbox", "mapbox2", ... -> "map", "map2", ...
const LEGACY_SUBPLOT_ID = /^mapbox(\d*)$/;

function toModernSubplotId(id: string): string {
  return id.replace(LEGACY_SUBPLOT_ID, "map$1");
}

function isSpec(value: unknown): value is Spec {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function migrateTrace(trace: unknown): unknown {
  if (!isSpec(trace)) {
    return trace;
  }
  const { type, subplot, ...rest } = trace;
  return {
    ...rest,
    ...(typeof type === "string" && {
      type: LEGACY_TRACE_TYPES[type] ?? type,
    }),
    ...(typeof subplot === "string" && {
      subplot: toModernSubplotId(subplot),
    }),
  };
}

function migrateTraces(traces: unknown): unknown {
  return Array.isArray(traces) ? traces.map(migrateTrace) : traces;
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
  return migrated;
}

function migrateFrame(frame: unknown): unknown {
  return isSpec(frame) ? { ...frame, data: migrateTraces(frame.data) } : frame;
}

/** Rewrites `scattermapbox`-style figures to their `scattermap` equivalents. */
export function migrateLegacyMapbox(figure: Spec): Spec {
  return {
    ...figure,
    data: migrateTraces(figure.data),
    layout: migrateLayout(figure.layout),
    ...(Array.isArray(figure.frames) && {
      frames: figure.frames.map(migrateFrame),
    }),
  };
}
