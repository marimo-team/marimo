/* Copyright 2026 Marimo. All rights reserved. */

import { useAtomValue, useStore } from "jotai";
import { useEffect } from "react";
import { initialModeAtom } from "@/core/mode";
import {
  initializeNotebookExportAtom,
  notebookExportSnapshotAtom,
  notebookNeedsExportAtom,
} from "@/core/wasm/export-state";
import { isWasm } from "@/core/wasm/utils";
import { useEventListener } from "@/hooks/useEventListener";

export function useNotebookBeforeUnload(needsSave: boolean): void {
  const store = useStore();
  const mode = useAtomValue(initialModeAtom);
  const wasm = isWasm();

  useEffect(() => {
    if (!wasm || mode !== "edit") {
      return;
    }
    const observe = () => store.set(initializeNotebookExportAtom);
    const unsubscribe = store.sub(notebookExportSnapshotAtom, observe);
    observe();
    return unsubscribe;
  }, [store, mode, wasm]);

  useEventListener(window, "beforeunload", (event) => {
    const shouldWarn = wasm
      ? mode === "edit" && store.get(notebookNeedsExportAtom)
      : needsSave;
    if (shouldWarn) {
      event.preventDefault();
      event.returnValue =
        "You have unsaved changes. Are you sure you want to leave?";
      return event.returnValue;
    }
  });
}
