/* Copyright 2026 Marimo. All rights reserved. */

import type { ModelId } from "@marimo-team/client/protocol";
import type { ReactNode } from "react";
import {
  type ModelContract,
  type ModelState,
  type ReadyWidgetModel,
  useWidgetModel,
} from "@/core/notebook";
import { renderError } from "./BadPlugin";

interface Props<Config, State extends ModelState> {
  contract: ModelContract<Config, State>;
  id: ModelId;
  fallback: ReactNode;
  children: (model: ReadyWidgetModel<Config, State>) => ReactNode;
}

export function WidgetModel<Config, State extends ModelState>({
  contract,
  id,
  fallback,
  children,
}: Props<Config, State>) {
  const model = useWidgetModel(contract, id);
  switch (model.status) {
    case "unavailable":
      return fallback;
    case "error":
      return renderError(model.error, { id, contract: contract.id });
    case "ready":
      return children(model);
  }
}
