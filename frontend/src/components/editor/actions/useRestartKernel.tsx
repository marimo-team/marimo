/* Copyright 2026 Marimo. All rights reserved. */

import { useStore } from "jotai";
import { useImperativeModal } from "@/components/modal/ImperativeModal";
import { AlertDialogDestructiveAction } from "@/components/ui/alert-dialog";
import { useRequestClient } from "@/core/network/requests";
import { needsSaveAtom } from "@/core/saving/state";
import { reloadSafe } from "@/utils/reload-safe";

export function useRestartKernel() {
  const store = useStore();
  const { openConfirm } = useImperativeModal();
  const { sendRestart } = useRequestClient();

  return () => {
    let description =
      "This will restart the Python kernel. You'll lose all data that's in memory.";
    if (store.get(needsSaveAtom)) {
      description +=
        " You will also lose any unsaved changes, so make sure to save your work before restarting.";
    }

    openConfirm({
      title: "Restart Kernel",
      description,
      variant: "destructive",
      confirmAction: (
        <AlertDialogDestructiveAction
          onClick={async () => {
            await sendRestart();
            reloadSafe();
          }}
          aria-label="Confirm Restart"
        >
          Restart
        </AlertDialogDestructiveAction>
      ),
    });
  };
}
