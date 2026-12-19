/* Copyright 2026 Marimo. All rights reserved. */

import type { NotebookId } from "@marimo-team/client/protocol";
import { Logger } from "@/utils/Logger";
import { isRecord } from "@/utils/records";
import type { ExportedFile } from "../network/types";
import type { DocumentModel } from "../notebook/document";

const REQUEST_TYPE = "marimo:export-notebook-source";
const RESPONSE_TYPE = "marimo:export-notebook-source:response";
const WORKSPACE_REQUEST_TYPE = "marimo:export-notebook-workspace";
const WORKSPACE_RESPONSE_TYPE = "marimo:export-notebook-workspace:response";

type NotebookSource = Pick<ExportedFile<string>, "filename" | "contents">;
interface NotebookWorkspace {
  filename: string;
  notebookPath: string;
  archive: Blob;
}

export interface WorkspaceExportOptions {
  exclude: string[];
}

export interface EditorReadyEvent {
  type: "marimo:editor-ready";
  version: 1;
  capabilities: ("export-notebook-source" | "export-notebook-workspace")[];
}

export interface NotebookSourceExportRequest {
  type: typeof REQUEST_TYPE;
  version: 1;
  requestId: string;
}

export type NotebookWorkspaceExportRequest = Omit<
  NotebookSourceExportRequest,
  "type"
> & {
  type: typeof WORKSPACE_REQUEST_TYPE;
};

type ExportResponse<Type, Result> = {
  type: Type;
  version: 1;
  requestId: string;
} & (({ ok: true } & Result) | { ok: false; error: "export-failed" });

export type NotebookSourceExportResponse = ExportResponse<
  typeof RESPONSE_TYPE,
  NotebookSource
>;

export type NotebookWorkspaceExportResponse = ExportResponse<
  typeof WORKSPACE_RESPONSE_TYPE,
  NotebookWorkspace
>;

function isExportRequest(
  data: unknown,
): data is NotebookSourceExportRequest | NotebookWorkspaceExportRequest {
  return (
    isRecord(data) &&
    (data.type === REQUEST_TYPE || data.type === WORKSPACE_REQUEST_TYPE) &&
    data.version === 1 &&
    typeof data.requestId === "string" &&
    data.requestId.length > 0
  );
}

function parseParentOrigin(
  origin: string | null | undefined,
): string | undefined {
  if (!origin || !/^https?:\/\/[^/?#@\\\s]+$/i.test(origin)) {
    return;
  }
  try {
    return new URL(origin).origin;
  } catch {
    return;
  }
}

/** Register for the lifetime of an opted-in WASM editor. */
export function registerNotebookSourceExport({
  frame,
  allowedOrigin,
  flush,
  exportSource,
  exportWorkspace,
}: {
  frame: Window;
  allowedOrigin?: string | null;
  flush: DocumentModel["flush"];
  exportSource: (notebookId: NotebookId) => Promise<NotebookSource>;
  exportWorkspace?: (notebookId: NotebookId) => Promise<NotebookWorkspace>;
}): (() => void) | undefined {
  const parent = frame.parent;
  const parentOrigin = parseParentOrigin(allowedOrigin);
  if (parent === frame || frame.origin === "null" || !parentOrigin) {
    return;
  }

  let disposed = false;
  async function onMessage(event: MessageEvent<unknown>) {
    if (
      event.source !== parent ||
      event.origin !== parentOrigin ||
      !isExportRequest(event.data)
    ) {
      return;
    }

    const wantsWorkspace = event.data.type === WORKSPACE_REQUEST_TYPE;
    if (wantsWorkspace && !exportWorkspace) {
      return;
    }
    const reply = {
      version: 1,
      requestId: event.data.requestId,
    } as const;
    let response:
      | NotebookSourceExportResponse
      | NotebookWorkspaceExportResponse;
    try {
      const { notebook_id } = await flush();
      if (disposed) {
        return;
      }
      response =
        wantsWorkspace && exportWorkspace
          ? {
              ...reply,
              type: WORKSPACE_RESPONSE_TYPE,
              ok: true,
              ...(await exportWorkspace(notebook_id)),
            }
          : {
              ...reply,
              type: RESPONSE_TYPE,
              ok: true,
              ...(await exportSource(notebook_id)),
            };
    } catch (error) {
      if (disposed) {
        return;
      }
      Logger.error("Failed to export notebook", error);
      response = {
        ...reply,
        type: wantsWorkspace ? WORKSPACE_RESPONSE_TYPE : RESPONSE_TYPE,
        ok: false,
        error: "export-failed",
      };
    }
    if (!disposed) {
      parent.postMessage(response, parentOrigin);
    }
  }

  frame.addEventListener("message", onMessage);
  const ready: EditorReadyEvent = {
    type: "marimo:editor-ready",
    version: 1,
    capabilities: exportWorkspace
      ? ["export-notebook-source", "export-notebook-workspace"]
      : ["export-notebook-source"],
  };
  parent.postMessage(ready, parentOrigin);
  return () => {
    disposed = true;
    frame.removeEventListener("message", onMessage);
  };
}
