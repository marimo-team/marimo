/* Copyright 2026 Marimo. All rights reserved. */

import { useAtomValue, useSetAtom } from "jotai";
import useEvent from "react-use-event-hook";
import { useImperativeModal } from "@/components/modal/ImperativeModal";
import { prettyError } from "@/utils/errors";
import { updateQueryParams } from "@/utils/urls";
import { KnownQueryParams } from "../constants";
import { connectionAtom } from "../network/connection";
import { useRequestClient } from "../network/requests";
import { ConnectionState } from "../session/types";
import { filenameAtom } from "./file-state";

export function useFilename() {
  return useAtomValue(filenameAtom);
}

export function useUpdateFilename() {
  const connection = useAtomValue(connectionAtom);
  const setFilename = useSetAtom(filenameAtom);
  const { openAlert } = useImperativeModal();
  const { sendRename } = useRequestClient();

  return useEvent(async (name: string) => {
    if (connection.state !== ConnectionState.OPEN) {
      openAlert("Failed to save notebook: not connected to a kernel.");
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
    return name;
  });
}
