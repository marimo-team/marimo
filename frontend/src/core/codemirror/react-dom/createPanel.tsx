/* Copyright 2026 Marimo. All rights reserved. */

import type { EditorView, Panel, ViewUpdate } from "@codemirror/view";
import { Provider } from "jotai";
import { createRoot, type Root } from "react-dom/client";
import { store } from "@/core/state/jotai";

export function createPanel(
  view: EditorView,
  Component: React.ComponentType<{ view: EditorView }>,
  shouldRender: (update: ViewUpdate) => boolean = () => true,
): Panel {
  const dom = document.createElement("div");
  let root: Root | undefined;

  const render = () => {
    root?.render(
      <Provider store={store}>
        <Component view={view} />
      </Provider>,
    );
  };

  return {
    dom,
    mount() {
      root = createRoot(dom);
      render();
    },
    update(update) {
      if (shouldRender(update)) {
        render();
      }
    },
    destroy() {
      root?.unmount();
    },
  };
}
