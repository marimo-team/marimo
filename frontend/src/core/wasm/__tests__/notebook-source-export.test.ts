/* Copyright 2026 Marimo. All rights reserved. */

import { afterEach, describe, vi } from "vitest";
import { cellId } from "@/__tests__/branded";
import { test } from "@/core/notebook/document/__tests__/scenario-fixture";
import { assertExists } from "@/utils/assertExists";
import {
  registerNotebookSourceExport,
  type NotebookSourceExportRequest,
  type NotebookWorkspaceExportRequest,
} from "../notebook-source-export";

const parentOrigin = "https://host.example";
const request: NotebookSourceExportRequest = {
  type: "marimo:export-notebook-source",
  version: 1,
  requestId: "copy-1",
};
const workspaceRequest: NotebookWorkspaceExportRequest = {
  type: "marimo:export-notebook-workspace",
  version: 1,
  requestId: "workspace-1",
};

function embed() {
  const iframe = document.createElement("iframe");
  const url = new URL("https://editor.example/notebook.html");
  // The parent controls the iframe URL.
  url.searchParams.set("source-export-parent-origin", parentOrigin);
  iframe.src = url.href;
  document.body.append(iframe);
  const frame = iframe.contentWindow;
  assertExists(frame);
  const postMessage = vi.spyOn(frame.parent, "postMessage");
  return { frame, postMessage };
}

function sendRequest(
  frame: Window,
  origin: string,
  source: Window = frame.parent,
  data: unknown = request,
) {
  frame.dispatchEvent(new MessageEvent("message", { origin, source, data }));
}

afterEach(() => {
  document.body.replaceChildren();
  vi.restoreAllMocks();
});

describe("WASM notebook source export", () => {
  test("exports a pending edit after the host confirms it", async ({
    expect,
    session: { user, host, notebook },
  }) => {
    const cell = cellId("c3");
    const { frame, postMessage } = embed();
    const exportSource = vi.fn(async () => ({
      filename: "notebook.py",
      contents: host.document().cells.get(cell)?.code ?? "",
    }));
    const cleanup = registerNotebookSourceExport({
      frame,
      allowedOrigin: "https://HOST.example:443",
      flush: user.sync,
      exportSource,
    });
    assertExists(cleanup);
    expect(postMessage).toHaveBeenCalledExactlyOnceWith(
      {
        type: "marimo:editor-ready",
        version: 1,
        capabilities: ["export-notebook-source"],
      },
      parentOrigin,
    );
    postMessage.mockClear();

    user.changeCode(cell, "answer = 42");
    expect(notebook.edit).not.toHaveBeenCalled();
    sendRequest(frame, parentOrigin);
    await vi.advanceTimersByTimeAsync(0);
    expect(notebook.edit).toHaveBeenCalledOnce();

    const edit = await host.nextRequest();
    edit.process();
    edit.deliverResponse();
    await vi.advanceTimersByTimeAsync(0);
    expect(exportSource).not.toHaveBeenCalled();
    host.deliverDocument();
    await vi.advanceTimersByTimeAsync(0);

    expect(exportSource).toHaveBeenCalledExactlyOnceWith(
      host.document().revision.notebook_id,
    );
    expect(postMessage).toHaveBeenCalledExactlyOnceWith(
      {
        type: "marimo:export-notebook-source:response",
        version: 1,
        requestId: "copy-1",
        ok: true,
        filename: "notebook.py",
        contents: "answer = 42",
      },
      parentOrigin,
    );
    cleanup();
    sendRequest(frame, parentOrigin);
    expect(exportSource).toHaveBeenCalledOnce();
    expect(notebook.edit).toHaveBeenCalledOnce();
  });

  test.for([
    undefined,
    "*",
    "null",
    `${parentOrigin}/path`,
    "https://user@host.example",
  ])(
    "ignores requests from the parent with opt-in %j",
    async (optIn, { expect }) => {
      const { frame, postMessage } = embed();
      const flush = vi.fn();
      const exportSource = vi.fn();
      const cleanup = registerNotebookSourceExport({
        frame,
        allowedOrigin: optIn,
        flush,
        exportSource,
      });

      sendRequest(frame, parentOrigin);
      await Promise.resolve();
      expect(flush).not.toHaveBeenCalled();
      expect(exportSource).not.toHaveBeenCalled();
      expect(postMessage).not.toHaveBeenCalled();
      cleanup?.();
    },
  );

  test("ignores other origins, windows and unsupported messages", async ({
    expect,
  }) => {
    const { frame, postMessage } = embed();
    const otherFrame = embed().frame;
    const flush = vi.fn();
    const exportSource = vi.fn();
    const cleanup = registerNotebookSourceExport({
      frame,
      allowedOrigin: parentOrigin,
      flush,
      exportSource,
    });

    postMessage.mockClear();
    sendRequest(frame, "https://other.example");
    sendRequest(frame, parentOrigin, otherFrame);
    sendRequest(frame, parentOrigin, frame.parent, { ...request, version: 2 });
    await Promise.resolve();
    expect(flush).not.toHaveBeenCalled();
    expect(exportSource).not.toHaveBeenCalled();
    expect(postMessage).not.toHaveBeenCalled();
    cleanup?.();
  });

  test("returns a workspace ZIP only to the authorized parent", async ({
    expect,
    session: { host },
  }) => {
    const { frame, postMessage } = embed();
    const revision = host.document().revision;
    const flush = vi.fn(async () => revision);
    const exportSource = vi.fn();
    const archive = new Blob(["archive"], { type: "application/zip" });
    const exportWorkspace = vi.fn(async () => ({
      archive,
      filename: "notebook.zip",
      notebookPath: "notebook.py",
    }));
    const cleanup = registerNotebookSourceExport({
      frame,
      allowedOrigin: parentOrigin,
      flush,
      exportSource,
      exportWorkspace,
    });
    expect(postMessage).toHaveBeenCalledExactlyOnceWith(
      {
        type: "marimo:editor-ready",
        version: 1,
        capabilities: ["export-notebook-source", "export-notebook-workspace"],
      },
      parentOrigin,
    );
    postMessage.mockClear();

    sendRequest(frame, "https://other.example", frame.parent, workspaceRequest);
    await vi.advanceTimersByTimeAsync(0);
    expect(flush).not.toHaveBeenCalled();
    expect(postMessage).not.toHaveBeenCalled();

    sendRequest(frame, parentOrigin, frame.parent, workspaceRequest);
    await vi.advanceTimersByTimeAsync(0);
    expect(flush).toHaveBeenCalledOnce();
    expect(exportWorkspace).toHaveBeenCalledExactlyOnceWith(
      revision.notebook_id,
    );
    expect(exportSource).not.toHaveBeenCalled();
    expect(postMessage).toHaveBeenCalledExactlyOnceWith(
      {
        type: "marimo:export-notebook-workspace:response",
        version: 1,
        requestId: "workspace-1",
        ok: true,
        archive,
        filename: "notebook.zip",
        notebookPath: "notebook.py",
      },
      parentOrigin,
    );
    cleanup?.();
  });

  test("source export opt-in alone does not authorize workspace exports", async ({
    expect,
  }) => {
    const { frame, postMessage } = embed();
    const flush = vi.fn();
    const exportSource = vi.fn();
    const cleanup = registerNotebookSourceExport({
      frame,
      allowedOrigin: parentOrigin,
      flush,
      exportSource,
    });
    postMessage.mockClear();
    sendRequest(frame, parentOrigin, frame.parent, workspaceRequest);
    await Promise.resolve();
    expect(flush).not.toHaveBeenCalled();
    expect(exportSource).not.toHaveBeenCalled();
    expect(postMessage).not.toHaveBeenCalled();
    cleanup?.();
  });
});
