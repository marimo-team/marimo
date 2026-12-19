/* Copyright 2026 Marimo. All rights reserved. */

import { useAtomValue } from "jotai";
import { useEffect } from "react";
import type { AppConfig, UserConfig } from "@/core/config/config-schema";
import { KnownQueryParams } from "@/core/constants";
import { EditApp } from "@/core/edit-app";
import { getSessionId } from "@/core/kernel/session";
import { DocumentProvider } from "@/core/notebook/document";
import { runtimeAdapterAtom } from "@/core/runtime/adapter";
import { ConnectionState } from "@/core/session/types";
import { useNotebookSession } from "@/core/session/useNotebookSession";
import { PyodideBridge } from "@/core/wasm/bridge";
import {
  registerNotebookSourceExport,
  type WorkspaceExportOptions,
} from "@/core/wasm/notebook-source-export";
import { AppChrome } from "../editor/chrome/wrapper/app-chrome";

interface Props {
  userConfig: UserConfig;
  appConfig: AppConfig;
  sourceExportParentOrigin?: string | null;
  workspaceExport?: WorkspaceExportOptions | null;
}

const hideChrome = (() => {
  const url = new URL(window.location.href);
  return url.searchParams.get(KnownQueryParams.showChrome) === "false";
})();

/** Own the notebook session and provide its document model to the editor and its chrome. */
const EditPage = ({
  sourceExportParentOrigin,
  workspaceExport,
  ...props
}: Props) => {
  const { connection, reconnect, documentModel } = useNotebookSession({
    sessionId: getSessionId(),
  });
  const { kind } = useAtomValue(runtimeAdapterAtom);
  useEffect(() => {
    if (kind === "wasm" && connection.state === ConnectionState.OPEN) {
      return registerNotebookSourceExport({
        frame: window,
        allowedOrigin: sourceExportParentOrigin,
        flush: documentModel.flush,
        exportSource: (id) => PyodideBridge.INSTANCE.exportNotebookSource(id),
        exportWorkspace: workspaceExport
          ? (id) =>
              PyodideBridge.INSTANCE.exportNotebookWorkspace(
                id,
                workspaceExport.exclude,
              )
          : undefined,
      });
    }
  }, [
    kind,
    connection.state,
    documentModel,
    sourceExportParentOrigin,
    workspaceExport,
  ]);

  const app = (
    <EditApp
      {...props}
      hideControls={hideChrome}
      connection={connection}
      reconnect={reconnect}
    />
  );

  return (
    <DocumentProvider model={documentModel}>
      {hideChrome ? app : <AppChrome>{app}</AppChrome>}
    </DocumentProvider>
  );
};

export default EditPage;
