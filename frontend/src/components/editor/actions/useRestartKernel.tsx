/* Copyright 2026 Marimo. All rights reserved. */

import { useStore } from "jotai";
import { useImperativeModal } from "@/components/modal/ImperativeModal";
import { AlertDialogDestructiveAction } from "@/components/ui/alert-dialog";
import { useRequestClient } from "@/core/network/requests";
import { needsSaveAtom } from "@/core/saving/state";
import { reloadSafe } from "@/utils/reload-safe";

export function useRestartKernel() {
  const { openConfirm } = useImperativeModal();
  const { sendRestart } = useRequestClient();
  const store = useStore();

  return () => {
    openConfirm({
      title: "Restart Kernel",
      description: store.get(needsSaveAtom)
        ? "You'll lose your unsaved changes and all data in memory. Save your notebook first to keep your changes."
        : "Restarting will clear all variables and data from memory.",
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
