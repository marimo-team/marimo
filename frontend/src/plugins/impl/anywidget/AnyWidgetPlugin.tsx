/* Copyright 2026 Marimo. All rights reserved. */

import { atom, useAtomValue } from "jotai";
import { useEffect, useRef, useState } from "react";
import { z } from "zod";
import { islandsHydratedAtom } from "@/core/islands/state";
import { activeNotebookFrameAtom } from "@/core/session/active-notebook";
import { createKeyedAtomHook } from "@/core/state/create-keyed-atom-hook";
import { isStaticNotebook } from "@/core/static/static-state";
import { createPlugin } from "@/plugins/core/builder";
import type { IPluginProps } from "@/plugins/types";
import { ErrorBanner } from "../common/error-banner";
import { WIDGET_REGISTRY } from "./registry";
import { isWidgetModelId, type WidgetModelId } from "./types";

/**
 * The component's only data attribute; everything else arrives through
 * the model's comm messages, keyed by this id.
 */
interface Data {
  modelId: WidgetModelId;
  hostModel?: boolean;
}

/**
 * Value payload sent by the frontend on state updates.
 *
 * The initial value from the backend is empty — `model_id` is passed
 * via immutable data attributes (`args`) so it survives value overwrites.
 */
interface ModelIdRef {
  model_id?: WidgetModelId;
}

export const AnyWidgetPlugin = createPlugin<ModelIdRef>("marimo-anywidget")
  .withData(
    z.object({
      hostModel: z.boolean().optional(),
      modelId: z.custom<WidgetModelId>(isWidgetModelId, {
        message: "Expected a non-empty widget model id",
      }),
    }),
  )
  .withFunctions({})
  .renderer((props) => <AnyWidgetSlot key={props.data.modelId} {...props} />);

const useAvailability = createKeyedAtomHook((id: WidgetModelId | null) =>
  atom((get) => {
    if (id === null) {
      return "available";
    }
    const frame = get(activeNotebookFrameAtom);
    if (!frame || !get(frame.notebookAtom)) {
      return "pending";
    }
    return get(frame.modelsAtom).has(id) ? "available" : "removed";
  }),
);

/**
 * React adapter for a runtime-owned view. React supplies only the render
 * target and its lifetime; the runtime owns models, generations, CSS,
 * composition, and hot reload.
 */
const AnyWidgetSlot = (props: IPluginProps<ModelIdRef, Data>) => {
  const { modelId } = props.data;
  const htmlRef = useRef<HTMLDivElement>(null);
  const [error, setError] = useState<Error>();
  const hydrated = useAtomValue(islandsHydratedAtom);
  const availability = useAvailability(
    props.data.hostModel && !isStaticNotebook() ? modelId : null,
  );
  const [shownId, setShownId] = useState<WidgetModelId>();
  if (availability === "available" && shownId !== modelId) {
    setShownId(modelId);
  }
  const canCreateView = hydrated && shownId === modelId;

  useEffect(() => {
    if (!canCreateView) {
      return;
    }
    const el = htmlRef.current;
    if (!el) {
      return;
    }
    const controller = new AbortController();
    setError(undefined);
    WIDGET_REGISTRY.createView({
      modelId,
      el,
      signal: controller.signal,
    }).catch((error) => {
      if (!controller.signal.aborted) {
        setError(error instanceof Error ? error : new Error(String(error)));
      }
    });
    return () => controller.abort();
  }, [canCreateView, modelId]);

  return (
    <>
      {error ? <ErrorBanner error={error} /> : null}
      {availability === "removed" && shownId !== modelId ? (
        <span>Widget is no longer available.</span>
      ) : null}
      <div ref={htmlRef} inert={availability !== "available" || undefined} />
    </>
  );
};

export const visibleForTesting = {
  AnyWidgetSlot,
};
