/* Copyright 2026 Marimo. All rights reserved. */
import { type JSX, useEffect } from "react";
import { z } from "zod";
import {
  getUIElementObjectId,
  subscribeToChildValues,
} from "../../core/dom/ui-element";
import { UI_ELEMENT_REGISTRY } from "../../core/dom/uiregistry";
import type { IPlugin, IPluginProps, Setter } from "../types";

// key => value updates
type T = Record<string, unknown> | null;

interface Data {
  label: string | null;
  // mapping from elementId to key
  elementIds: Record<string, string>;
}

export class DictPlugin implements IPlugin<T, Data> {
  public tagName = "marimo-dict";

  public validator = z.object({
    label: z.string().nullable(),
    elementIds: z.record(z.string(), z.string()),
  });

  public render(props: IPluginProps<T, Data>): JSX.Element {
    return (
      <Dict {...props.data} host={props.host} setValue={props.setValue}>
        {props.children}
      </Dict>
    );
  }
}

interface DictProps extends Data {
  host: HTMLElement;
  setValue: Setter<T>;
  children?: React.ReactNode | undefined;
}

const Dict = ({
  host,
  elementIds,
  setValue,
  children,
}: DictProps): React.ReactNode => {
  useEffect(() => {
    return subscribeToChildValues((childId, value, source) => {
      const key = elementIds[childId];
      if (key === undefined) {
        return;
      }
      if (source === "input") {
        setValue((prev) => ({ ...prev, [key]: value }));
        return;
      }
      const id = getUIElementObjectId(host);
      if (id) {
        const current = UI_ELEMENT_REGISTRY.lookupValue(id);
        if (typeof current === "object") {
          UI_ELEMENT_REGISTRY.syncModelValue(id, { ...current, [key]: value });
        }
      }
    });
  }, [elementIds, host, setValue]);

  return children;
};
