/* Copyright 2026 Marimo. All rights reserved. */

import { useStore } from "jotai";
import useEvent from "react-use-event-hook";
import { useImperativeModal } from "@/components/modal/ImperativeModal";
import { prettyError } from "@/utils/errors";
import { waitForRuntime } from "../executions/atoms";
import { connectionAtom } from "../network/connection";
import { canEditAtom } from "../notebook";
import { ConnectionState } from "../session/types";

/** Renaming, formatting and layout writes precede the document flush. */
export function useWaitForSave() {
  const store = useStore();
  const { openAlert } = useImperativeModal();
  return useEvent(async () => {
    if (store.get(connectionAtom).state !== ConnectionState.OPEN) {
      openAlert("Failed to save notebook: not connected to a kernel.");
      return false;
    }
    try {
      await waitForRuntime(store, "attached");
      return store.get(canEditAtom);
    } catch (error) {
      openAlert(`Failed to save notebook: ${prettyError(error)}`);
      return false;
    }
  });
}
