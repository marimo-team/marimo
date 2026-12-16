/* Copyright 2026 Marimo. All rights reserved. */

import { useAtomValue, useSetAtom } from "jotai";
import useEvent from "react-use-event-hook";
import { useImperativeModal } from "@/components/modal/ImperativeModal";
import { prettyError } from "@/utils/errors";
import { Paths } from "@/utils/paths";
import { updateQueryParams } from "@/utils/urls";
import { getAppConfig } from "../config/config";
import { KnownQueryParams } from "../constants";
import { useRequestClient } from "../network/requests";
import { useWaitForSave } from "./useWaitForSave";
import { filenameAtom } from "./file-state";

export function useFilename() {
  return useAtomValue(filenameAtom);
}

export function useUpdateFilename() {
  const waitForSave = useWaitForSave();
  const setFilename = useSetAtom(filenameAtom);
  const { openAlert } = useImperativeModal();
  const { sendRename } = useRequestClient();

  return useEvent(async (name: string) => {
    if (!(await waitForSave())) {
      return null;
    }
    try {
      await sendRename({ filename: name });
    } catch (error) {
      openAlert(prettyError(error));
      return null;
    }
    updateQueryParams((params) => params.set(KnownQueryParams.filePath, name));
    setFilename(name);
    document.title =
      getAppConfig().app_title || Paths.basename(name) || "Untitled Notebook";
    return name;
  });
}
