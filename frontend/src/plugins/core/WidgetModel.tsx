/* Copyright 2026 Marimo. All rights reserved. */

import type { WidgetRpcs } from "@marimo-team/client";
import type { JsonValue, ModelId } from "@marimo-team/client/protocol";
import { type ReactNode, useEffect } from "react";
import type { z } from "zod";
import { getUIElementObjectId } from "@/core/dom/ui-element";
import { UI_ELEMENT_REGISTRY } from "@/core/dom/uiregistry";
import {
  type ModelContract,
  type ReadyWidgetModel,
  useWidgetModel,
} from "@/core/notebook";
import { isStaticNotebook } from "@/core/static/static-state";
import type { IPluginProps } from "../types";
import { renderError } from "./BadPlugin";

type State<Value extends JsonValue> = Record<"value", z.ZodType<Value, Value>>;

export function getWidgetModelId(host: HTMLElement): ModelId | undefined {
  return isStaticNotebook() ? undefined : host.parentElement?.dataset.modelId;
}

interface Props<Config, Value extends JsonValue, Rpcs extends WidgetRpcs> {
  contract: ModelContract<Config, State<Value>, Rpcs>;
  id: ModelId;
  plugin: Pick<IPluginProps<Value, unknown>, "host" | "value" | "setValue">;
  fallback: ReactNode;
  children: (
    model: Pick<
      ReadyWidgetModel<Config, State<Value>, Rpcs>,
      "config" | "writable" | "rpcs"
    > & {
      value: Value;
      setValue: (value: Value) => void;
    },
  ) => ReactNode;
}

export function WidgetModel<
  Config,
  Value extends JsonValue,
  Rpcs extends WidgetRpcs = Record<never, never>,
>({ contract, id, plugin, fallback, children }: Props<Config, Value, Rpcs>) {
  const model = useWidgetModel(contract, id);
  const { host } = plugin;
  const isClone = host.parentElement?.hasAttribute("data-model-clone");
  const state = model.status === "ready" ? model.state : undefined;
  useEffect(() => {
    // Python can update a child without a local edit, including while disconnected.
    if (isClone && state) {
      const objectId = getUIElementObjectId(host);
      if (objectId) {
        UI_ELEMENT_REGISTRY.syncModelValue(objectId, state.value);
      }
    }
  }, [host, isClone, state]);

  switch (model.status) {
    case "unavailable":
      return fallback;
    case "error":
      return renderError(model.error, { id, contract: contract.id });
    case "ready":
      return children({
        config: model.config,
        writable: model.writable,
        rpcs: model.rpcs,
        value: isClone ? plugin.value : model.state.value,
        setValue: isClone
          ? plugin.setValue
          : (value) =>
              model.patch({ value } as Parameters<typeof model.patch>[0]),
      });
  }
}
