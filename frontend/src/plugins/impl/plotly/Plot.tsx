/* Copyright 2026 Marimo. All rights reserved. */

import type * as PlotlyTypes from "plotly.js";
// Import the pre-built dist bundle, not the source entry point.
// The source entry point requires Node.js polyfills (e.g. `buffer/`)
// that are unavailable in the browser/bundler environment.
// oxlint-disable-next-line typescript/ban-ts-comment
// @ts-expect-error — no type declarations for dist path, we use PlotlyTypes above
import Plotly from "plotly.js/dist/plotly";
import { useEffect, useRef } from "react";
import { isSceneLayoutKey } from "./usePlotlyLayout";

interface PlotlySceneFullLayout {
  dragmode?: PlotlyTypes.Scene["dragmode"];
  _scene?: {
    getCamera?: () => PlotlyTypes.Scene["camera"];
  };
}

// Plotly attaches `on`, `removeListener`, and `_fullLayout` to the DOM element at runtime.
// The @types/plotly.js PlotlyHTMLElement type includes `on` and `removeAllListeners`
// but not the per-handler `removeListener` or internal `_fullLayout`. We extend the type to include them.
interface PlotlyElement extends PlotlyTypes.PlotlyHTMLElement {
  removeListener(event: string, handler: (...args: never[]) => void): void;
  _fullLayout?: Record<string, unknown>;
}

function getSceneUiRevision(
  layout: Partial<PlotlyTypes.Layout>,
  sceneKey: string,
): unknown {
  const scene = (layout as Record<string, unknown>)[sceneKey];
  if (scene && typeof scene === "object" && "uirevision" in scene) {
    const sceneRev = (scene as { uirevision?: unknown }).uirevision;
    if (sceneRev !== undefined) {
      return sceneRev;
    }
  }
  return layout.uirevision;
}

/**
 * Reads live 3D WebGL camera and dragmode from Plotly's rendered `_fullLayout`
 * before `Plotly.react` runs, preserving interactions (such as mouse-wheel zoom)
 * that Plotly does not always write back to `layout` or emit via `plotly_relayout`.
 * Preservation is gated per scene on a truthy `scene.uirevision ?? layout.uirevision`
 * matching the immediately preceding render.
 */
function withLiveSceneCameras(
  el: PlotlyElement,
  layout: Partial<PlotlyTypes.Layout>,
  prevGlobalRevision: unknown,
  prevSceneRevisions: Map<string, unknown>,
): {
  layout: Partial<PlotlyTypes.Layout>;
  nextSceneRevisions: Map<string, unknown>;
} {
  const fullLayout = el._fullLayout;
  const nextSceneRevisions = new Map<string, unknown>();
  const sceneKeys = new Set<string>([
    ...Object.keys(layout).filter(isSceneLayoutKey),
    ...(fullLayout ? Object.keys(fullLayout).filter(isSceneLayoutKey) : []),
  ]);

  let updated: Record<string, unknown> | null = null;
  for (const key of sceneKeys) {
    const effectiveRev = getSceneUiRevision(layout, key);
    nextSceneRevisions.set(key, effectiveRev);

    const prevRev = prevSceneRevisions.has(key)
      ? prevSceneRevisions.get(key)
      : prevGlobalRevision;
    if (!effectiveRev || effectiveRev !== prevRev) {
      continue;
    }

    const rawFullScene = fullLayout?.[key];
    if (!rawFullScene || typeof rawFullScene !== "object") {
      continue;
    }
    const fullScene = rawFullScene as PlotlySceneFullLayout;
    const liveCamera = fullScene._scene?.getCamera?.();
    if (!liveCamera && fullScene.dragmode === undefined) {
      continue;
    }
    if (!updated) {
      updated = { ...layout };
    }
    const baseScene = updated[key];
    updated[key] = {
      ...(baseScene && typeof baseScene === "object" ? baseScene : {}),
      ...(fullScene.dragmode !== undefined
        ? { dragmode: fullScene.dragmode }
        : {}),
      ...(liveCamera ? { camera: liveCamera } : {}),
    };
  }

  return {
    layout: (updated as Partial<PlotlyTypes.Layout>) ?? layout,
    nextSceneRevisions,
  };
}

export interface Figure {
  data: PlotlyTypes.Data[];
  layout: Partial<PlotlyTypes.Layout>;
  frames: PlotlyTypes.Frame[] | null;
}

export interface PlotProps {
  mathJaxReady: boolean;
  data: PlotlyTypes.Data[];
  layout: Partial<PlotlyTypes.Layout>;
  frames?: PlotlyTypes.Frame[];
  config?: Partial<PlotlyTypes.Config>;
  className?: string;
  style?: React.CSSProperties;
  useResizeHandler?: boolean;
  divId?: string;
  onRelayout?: (event: PlotlyTypes.PlotRelayoutEvent) => void;
  onRelayouting?: (event: PlotlyTypes.PlotRelayoutEvent) => void;
  onSelected?: (event: PlotlyTypes.PlotSelectionEvent) => void;
  onDeselect?: () => void;
  onClick?: (event: PlotlyTypes.PlotMouseEvent) => void;
  onSunburstClick?: (event: PlotlyTypes.PlotMouseEvent) => void;
  onTreemapClick?: (event: PlotlyTypes.PlotMouseEvent) => void;
  onError?: (err: Error) => void;
}

// Plotly event name convention:
//   - events are attached as `'plotly_' + name.toLowerCase()`
//   - react props are `'on' + name`
const EVENT_NAMES = [
  "Relayout",
  "Relayouting",
  "Selected",
  "Deselect",
  "Click",
  "SunburstClick",
  "TreemapClick",
] as const;

type EventName = (typeof EVENT_NAMES)[number];

function propName(event: EventName): keyof PlotProps {
  return `on${event}` as keyof PlotProps;
}

function plotlyEventName(event: EventName): string {
  return `plotly_${event.toLowerCase()}`;
}

export const Plot = (props: PlotProps) => {
  const containerRef = useRef<HTMLDivElement>(null);
  const pendingRender = useRef<Promise<boolean> | null>(null);
  const needsMathRedraw = useRef(!props.mathJaxReady);
  const prevGlobalUiRevision =
    useRef<PlotlyTypes.Layout["uirevision"]>(undefined);
  const prevSceneRevisions = useRef<Map<string, unknown>>(new Map());

  const {
    data,
    layout,
    config,
    frames,
    className,
    style,
    useResizeHandler,
    divId,
    onError,
  } = props;

  // Render / update the plot
  useEffect(() => {
    const el = containerRef.current;
    if (!el) {
      return;
    }

    const { layout: effectiveLayout, nextSceneRevisions } =
      withLiveSceneCameras(
        el as unknown as PlotlyElement,
        layout,
        prevGlobalUiRevision.current,
        prevSceneRevisions.current,
      );
    prevGlobalUiRevision.current = layout.uirevision;
    prevSceneRevisions.current = nextSceneRevisions;

    pendingRender.current = Plotly.react(el, data, effectiveLayout, config)
      .then(() => {
        if (frames && frames.length > 0) {
          return Plotly.addFrames(el as unknown as PlotlyTypes.Root, frames);
        }
      })
      .then(
        () => true,
        (error: Error) => {
          onError?.(error);
          return false;
        },
      );
  }, [data, layout, config, frames, onError]);

  // A new render can replace pendingRender while the redraw is waiting for it.
  useEffect(() => {
    const el = containerRef.current;
    if (!el || !props.mathJaxReady || !needsMathRedraw.current) {
      return;
    }
    let cancelled = false;
    void pendingRender.current
      ?.then((rendered) => {
        if (cancelled) {
          return;
        }
        needsMathRedraw.current = false;
        if (rendered) {
          return Plotly.redraw(el);
        }
      })
      .catch((error: Error) => onError?.(error));
    return () => {
      cancelled = true;
    };
  });

  // Sync event handlers
  useEffect(
    () => {
      const el = containerRef.current;
      if (!el) {
        return;
      }

      const plotlyEl = el as unknown as PlotlyElement;

      // oxlint-disable-next-line typescript/ban-types -- Plotly's event API uses generic function references
      const attached: {
        plotlyName: string;
        handler: (...args: never[]) => void;
      }[] = [];

      for (const name of EVENT_NAMES) {
        const handler = props[propName(name)];
        if (typeof handler === "function") {
          const plotlyName = plotlyEventName(name);
          plotlyEl.on(plotlyName as never, handler as never);
          attached.push({
            plotlyName,
            handler: handler as (...args: never[]) => void,
          });
        }
      }

      return () => {
        for (const { plotlyName, handler } of attached) {
          plotlyEl.removeListener(plotlyName, handler as never);
        }
      };
      // Re-sync whenever any event handler prop changes
      // oxlint-disable-next-line react-hooks/exhaustive-deps
    },
    EVENT_NAMES.map((name) => props[propName(name)]),
  );

  // Window resize handler
  useEffect(() => {
    if (!useResizeHandler) {
      return;
    }

    const el = containerRef.current;
    if (!el) {
      return;
    }

    const handler = () => {
      Plotly.Plots.resize(el as unknown as PlotlyTypes.Root);
    };

    window.addEventListener("resize", handler);
    return () => {
      window.removeEventListener("resize", handler);
    };
  }, [useResizeHandler]);

  // Cleanup on unmount
  useEffect(() => {
    const el = containerRef.current;
    return () => {
      if (el) {
        Plotly.purge(el as unknown as PlotlyTypes.Root);
      }
    };
  }, []);

  return (
    <div id={divId} className={className} style={style} ref={containerRef} />
  );
};
