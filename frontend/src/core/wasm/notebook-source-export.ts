/* Copyright 2026 Marimo. All rights reserved. */

import type { NotebookId } from "@marimo-team/client/protocol";
import { Logger } from "@/utils/Logger";
import { isRecord } from "@/utils/records";
import type { ExportedFile } from "../network/types";
import type { DocumentModel } from "../notebook/document";

const REQUEST_TYPE = "marimo:export-notebook-source";
const RESPONSE_TYPE = "marimo:export-notebook-source:response";

type NotebookSource = Pick<ExportedFile<string>, "filename" | "contents">;

export interface EditorReadyEvent {
  type: "marimo:editor-ready";
  version: 1;
  capabilities: "export-notebook-source"[];
}

export interface NotebookSourceExportRequest {
  type: typeof REQUEST_TYPE;
  version: 1;
  requestId: string;
}

export type NotebookSourceExportResponse = {
  type: typeof RESPONSE_TYPE;
  version: 1;
  requestId: string;
} & (({ ok: true } & NotebookSource) | { ok: false; error: "export-failed" });

function isExportRequest(data: unknown): data is NotebookSourceExportRequest {
  return (
    isRecord(data) &&
    data.type === REQUEST_TYPE &&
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
}: {
  frame: Window;
  allowedOrigin?: string | null;
  flush: DocumentModel["flush"];
  exportSource: (notebookId: NotebookId) => Promise<NotebookSource>;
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

    const reply = {
      type: RESPONSE_TYPE,
      version: 1,
      requestId: event.data.requestId,
    } as const;
    let response: NotebookSourceExportResponse;
    try {
      const { notebook_id } = await flush();
      if (disposed) {
        return;
      }
      const { filename, contents } = await exportSource(notebook_id);
      response = { ...reply, ok: true, filename, contents };
    } catch (error) {
      if (disposed) {
        return;
      }
      Logger.error("Failed to export notebook source", error);
      response = { ...reply, ok: false, error: "export-failed" };
    }
    if (!disposed) {
      parent.postMessage(response, parentOrigin);
    }
  }

  frame.addEventListener("message", onMessage);
  const ready: EditorReadyEvent = {
    type: "marimo:editor-ready",
    version: 1,
    capabilities: ["export-notebook-source"],
  };
  parent.postMessage(ready, parentOrigin);
  return () => {
    disposed = true;
    frame.removeEventListener("message", onMessage);
  };
}
