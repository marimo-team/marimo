/* Copyright 2026 Marimo. All rights reserved. */

import { dequal as isEqual } from "dequal";
import type * as Plotly from "plotly.js";
import { useEffect, useRef, useState } from "react";
import { Objects } from "@/utils/objects";
import type { Figure } from "./Plot";

/**
 * Keys that are preserved across figure updates when set by user interaction.
 * These include dragmode and axis settings that users may adjust.
 */
export const PERSISTED_LAYOUT_KEYS = ["dragmode", "xaxis", "yaxis"] as const;

/**
 * Keys that are omitted from layout updates unless they changed in the figure.
 * This prevents overwriting user interactions like zoom/pan.
 */
export const LAYOUT_OMIT_KEYS: (keyof Plotly.Layout)[] = [
  "autosize",
  "dragmode",
  "xaxis",
  "yaxis",
];

const SCENE_KEY_PATTERN = /^scene\d*$/;

const GL3D_TRACE_TYPES = new Set([
  "cone",
  "isosurface",
  "mesh3d",
  "scatter3d",
  "streamtube",
  "surface",
  "volume",
]);

export function isSceneLayoutKey(key: string): boolean {
  return SCENE_KEY_PATTERN.test(key);
}

function getSceneTraceTypes(figure: Figure): Map<string, string[]> {
  const scenes = new Map<string, string[]>();
  for (const trace of figure.data) {
    const type = trace.type ?? "scatter";
    if (!GL3D_TRACE_TYPES.has(type)) {
      continue;
    }
    const rawScene = (trace as { scene?: unknown }).scene;
    const sceneKey =
      typeof rawScene === "string" && isSceneLayoutKey(rawScene)
        ? rawScene
        : "scene";
    const list = scenes.get(sceneKey);
    if (list) {
      list.push(type);
    } else {
      scenes.set(sceneKey, [type]);
    }
  }
  return scenes;
}

function applySceneRevisions(
  layout: Partial<Plotly.Layout>,
  globalRevision: number,
  sceneRevisions: Map<string, number>,
): Partial<Plotly.Layout> {
  const effectiveGlobal =
    layout.uirevision === undefined ? globalRevision : layout.uirevision;
  const result: Record<string, unknown> =
    layout.uirevision === undefined
      ? { ...layout, uirevision: effectiveGlobal }
      : { ...layout };

  if (!effectiveGlobal || sceneRevisions.size === 0) {
    return result as Partial<Plotly.Layout>;
  }

  for (const [sceneKey, sceneRev] of sceneRevisions) {
    const existing = result[sceneKey];
    const sceneObj =
      existing && typeof existing === "object"
        ? (existing as Record<string, unknown>)
        : undefined;
    if (sceneObj?.uirevision !== undefined) {
      continue;
    }
    result[sceneKey] = {
      ...sceneObj,
      uirevision: `${String(effectiveGlobal)}:${sceneRev}`,
    };
  }

  return result as Partial<Plotly.Layout>;
}

/**
 * Creates the initial layout for a Plotly figure with sensible defaults.
 */
export function createInitialLayout(figure: Figure): Partial<Plotly.Layout> {
  // Enable autosize if width is not specified
  const shouldAutoSize = figure.layout.width === undefined;
  return {
    autosize: shouldAutoSize,
    dragmode: "select",
    height: 540,
    // Prioritize user's config
    ...figure.layout,
  };
}

/**
 * Returns true if two figures have compatible trace types.
 * When traces are incompatible (different types, count, or order), axis settings
 * from the old figure should not be preserved as they would distort the
 * new chart. See https://github.com/marimo-team/marimo/issues/5898
 */
export function hasCompatibleTraces(prev: Figure, next: Figure): boolean {
  if (prev.data.length !== next.data.length) {
    return false;
  }
  return prev.data.every(
    (trace, i) =>
      (trace.type ?? "scatter") === (next.data[i]?.type ?? "scatter"),
  );
}

/**
 * Computes the updated layout when the figure changes.
 * Preserves user-interaction values (dragmode, xaxis, yaxis) while
 * taking everything else from the new figure's layout.
 *
 * When trace types change, only dragmode is preserved — axis settings
 * are reset to let Plotly auto-compute ranges for the new chart type.
 */
export function computeLayoutOnFigureChange(
  nextFigure: Figure,
  prevFigure: Figure,
  prevLayout: Partial<Plotly.Layout>,
): Partial<Plotly.Layout> {
  const base = createInitialLayout(nextFigure);
  if (hasCompatibleTraces(prevFigure, nextFigure)) {
    return {
      ...base,
      ...Objects.pick(prevLayout, PERSISTED_LAYOUT_KEYS),
    };
  }
  // Incompatible traces — only preserve dragmode, not axis settings
  return {
    ...base,
    ...("dragmode" in prevLayout ? { dragmode: prevLayout.dragmode } : {}),
  };
}

/**
 * Computes which keys to omit from layout updates based on what changed.
 * If a key changed in the figure, we should update it even if it's normally omitted.
 */
export function computeOmitKeys(
  currentLayout: Partial<Plotly.Layout>,
  previousLayout: Partial<Plotly.Layout>,
): Set<keyof Plotly.Layout> {
  const omitKeys = new Set<keyof Plotly.Layout>(LAYOUT_OMIT_KEYS);

  // If the key was updated externally (e.g. can be specifically passed in the config)
  // then we need to update the layout
  for (const key of omitKeys) {
    if (!isEqual(currentLayout[key], previousLayout[key])) {
      omitKeys.delete(key);
    }
  }

  return omitKeys;
}

/**
 * Computes the layout update when figure.layout changes.
 * Omits keys that shouldn't override user interactions unless they changed.
 */
export function computeLayoutUpdate(
  figureLayout: Partial<Plotly.Layout>,
  previousFigureLayout: Partial<Plotly.Layout>,
  prevLayout: Partial<Plotly.Layout>,
): Partial<Plotly.Layout> {
  const omitKeys = computeOmitKeys(figureLayout, previousFigureLayout);
  const layoutUpdate = Objects.omit(figureLayout, omitKeys);
  return { ...prevLayout, ...layoutUpdate };
}

interface UsePlotlyLayoutOptions {
  originalFigure: Figure;
  initialValue?: Partial<Plotly.Layout>;
}

interface UsePlotlyLayoutResult {
  figure: Figure;
  layout: Partial<Plotly.Layout>;
  setLayout: React.Dispatch<React.SetStateAction<Partial<Plotly.Layout>>>;
  handleReset: () => void;
}

/**
 * Hook that manages the Plotly figure and layout state.
 *
 * This hook handles:
 * - Cloning the figure to prevent Plotly mutations
 * - Managing layout state with proper preservation of user interactions
 * - Syncing layout when the figure changes
 * - Providing a reset function to restore original state
 */
export function usePlotlyLayout({
  originalFigure,
  initialValue,
}: UsePlotlyLayoutOptions): UsePlotlyLayoutResult {
  const [figure, setFigure] = useState(() => {
    // We clone the figure since Plotly mutates the figure in place
    return structuredClone(originalFigure);
  });

  const previousFigure = useRef(originalFigure);
  // Stable truthy uirevision (must not be 0, which Plotly treats as falsy)
  // lets Plot preserve live 3D WebGL scene cameras; per-scene revisions allow
  // resetting one scene when its 3D traces or Python scene config change.
  const uiRevisionRef = useRef(1);
  const sceneRevisionsRef = useRef<Map<string, number>>(new Map());

  const [layout, setLayout] = useState<Partial<Plotly.Layout>>(() => {
    return applySceneRevisions(
      {
        ...createInitialLayout(figure),
        ...Objects.pick(initialValue ?? {}, PERSISTED_LAYOUT_KEYS),
      },
      uiRevisionRef.current,
      sceneRevisionsRef.current,
    );
  });

  // Update figure and layout when originalFigure changes
  useEffect(() => {
    const previous = previousFigure.current;
    if (previous === originalFigure) {
      return;
    }
    previousFigure.current = originalFigure;
    const nextFigure = structuredClone(originalFigure);
    setFigure(nextFigure);

    const prevScenes = getSceneTraceTypes(previous);
    const nextScenes = getSceneTraceTypes(nextFigure);
    const prevLayoutRecord = previous.layout as Record<string, unknown>;
    const nextLayoutRecord = nextFigure.layout as Record<string, unknown>;
    const sceneKeys = new Set([
      ...prevScenes.keys(),
      ...nextScenes.keys(),
      ...Object.keys(prevLayoutRecord).filter(isSceneLayoutKey),
      ...Object.keys(nextLayoutRecord).filter(isSceneLayoutKey),
    ]);

    for (const sceneKey of sceneKeys) {
      if (!nextScenes.has(sceneKey) && !(sceneKey in nextLayoutRecord)) {
        sceneRevisionsRef.current.delete(sceneKey);
        continue;
      }
      const tracesChanged = !isEqual(
        prevScenes.get(sceneKey),
        nextScenes.get(sceneKey),
      );
      const specChanged = !isEqual(
        prevLayoutRecord[sceneKey],
        nextLayoutRecord[sceneKey],
      );
      if (tracesChanged || specChanged) {
        sceneRevisionsRef.current.set(
          sceneKey,
          (sceneRevisionsRef.current.get(sceneKey) ?? 1) + 1,
        );
      }
    }

    const globalRevision = uiRevisionRef.current;
    const sceneRevisions = new Map(sceneRevisionsRef.current);

    setLayout((prev) => {
      const updated = computeLayoutOnFigureChange(nextFigure, previous, prev);
      // Plotly mutates rendered axes during zoom. Compare against the input spec.
      const merged = computeLayoutUpdate(
        nextFigure.layout,
        previous.layout,
        updated,
      );
      return applySceneRevisions(merged, globalRevision, sceneRevisions);
    });
  }, [originalFigure]);

  const handleReset = () => {
    uiRevisionRef.current += 1;
    sceneRevisionsRef.current.clear();
    const nextFigure = structuredClone(originalFigure);
    setFigure(nextFigure);
    setLayout(
      applySceneRevisions(
        createInitialLayout(nextFigure),
        uiRevisionRef.current,
        sceneRevisionsRef.current,
      ),
    );
  };

  return {
    figure,
    layout,
    setLayout,
    handleReset,
  };
}
