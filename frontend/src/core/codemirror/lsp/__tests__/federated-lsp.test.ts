/* Copyright 2026 Marimo. All rights reserved. */

import { describe, expect, it, type Mocked, vi } from "vitest";
import type * as LSP from "vscode-languageserver-protocol";
import { FederatedLanguageServerClient } from "../federated-lsp";
import type { ILanguageServerClient } from "../types";

function createClient(
  supportedMethods: string[] = [],
): Mocked<ILanguageServerClient> {
  const client: Mocked<ILanguageServerClient> = {
    ready: true,
    capabilities: {},
    initializePromise: Promise.resolve(),
    clientCapabilities: {},
    initialize: vi.fn(),
    close: vi.fn(),
    hasCapability: vi.fn((method) => supportedMethods.includes(method)),
    textDocumentDidOpen: vi.fn().mockResolvedValue(false),
    textDocumentDidChange: vi.fn(),
    textDocumentDidClose: vi.fn(),
    textDocumentWillSave: vi.fn(),
    textDocumentWillSaveWaitUntil: vi.fn().mockResolvedValue(null),
    textDocumentDidSave: vi.fn(),
    textDocumentHover: vi.fn().mockResolvedValue({ contents: [] }),
    textDocumentCompletion: vi.fn().mockResolvedValue(null),
    completionItemResolve: vi.fn(),
    textDocumentDefinition: vi.fn().mockResolvedValue(null),
    textDocumentCodeAction: vi.fn().mockResolvedValue(null),
    codeActionResolve: vi.fn(),
    textDocumentRename: vi.fn().mockResolvedValue(null),
    textDocumentPrepareRename: vi.fn().mockResolvedValue(null),
    textDocumentSignatureHelp: vi.fn().mockResolvedValue(null),
    onNotification: vi.fn().mockReturnValue(() => true),
  };
  return client;
}

describe("FederatedLanguageServerClient", () => {
  it("routes requests using dynamic method capabilities", async () => {
    const staticOnlyClient = createClient();
    const dynamicClient = createClient(["textDocument/definition"]);
    const definition: LSP.Location = {
      uri: "file:///definition.py",
      range: {
        start: { line: 1, character: 2 },
        end: { line: 1, character: 5 },
      },
    };
    dynamicClient.textDocumentDefinition.mockResolvedValue(definition);
    const client = new FederatedLanguageServerClient([
      staticOnlyClient,
      dynamicClient,
    ]);
    const params: LSP.DefinitionParams = {
      textDocument: { uri: "file:///notebook.py" },
      position: { line: 0, character: 0 },
    };

    await expect(client.textDocumentDefinition(params)).resolves.toEqual(
      definition,
    );
    expect(client.hasCapability("textDocument/definition")).toBe(true);
    expect(staticOnlyClient.textDocumentDefinition).not.toHaveBeenCalled();
    expect(dynamicClient.textDocumentDefinition).toHaveBeenCalledWith(params);
  });

  it("prefers the first client's willSaveWaitUntil edits regardless of latency", async () => {
    const slowEdits: LSP.TextEdit[] = [
      {
        range: {
          start: { line: 0, character: 0 },
          end: { line: 0, character: 1 },
        },
        newText: "first",
      },
    ];
    const first = createClient();
    const second = createClient();
    // Answers last, but still wins
    first.textDocumentWillSaveWaitUntil.mockImplementation(
      () => new Promise((resolve) => setTimeout(() => resolve(slowEdits), 5)),
    );
    second.textDocumentWillSaveWaitUntil.mockResolvedValue([
      {
        range: {
          start: { line: 1, character: 0 },
          end: { line: 1, character: 1 },
        },
        newText: "second",
      },
    ]);
    const client = new FederatedLanguageServerClient([first, second]);

    await expect(
      client.textDocumentWillSaveWaitUntil({
        textDocument: { uri: "file:///notebook.py" },
        reason: 1,
      }),
    ).resolves.toEqual(slowEdits);
    expect(second.textDocumentWillSaveWaitUntil).toHaveBeenCalled();
  });

  it("skips clients that reject willSaveWaitUntil", async () => {
    const failing = createClient();
    const working = createClient();
    const edits: LSP.TextEdit[] = [
      {
        range: {
          start: { line: 0, character: 0 },
          end: { line: 0, character: 1 },
        },
        newText: "ok",
      },
    ];
    failing.textDocumentWillSaveWaitUntil.mockRejectedValue(
      new Error("server exploded"),
    );
    working.textDocumentWillSaveWaitUntil.mockResolvedValue(edits);
    const client = new FederatedLanguageServerClient([failing, working]);

    await expect(
      client.textDocumentWillSaveWaitUntil({
        textDocument: { uri: "file:///notebook.py" },
        reason: 1,
      }),
    ).resolves.toEqual(edits);
  });

  it("fans out document lifecycle and save notifications", async () => {
    const first = createClient();
    const second = createClient();
    second.textDocumentDidOpen.mockResolvedValue(true);
    const client = new FederatedLanguageServerClient([first, second]);
    const openParams: LSP.DidOpenTextDocumentParams = {
      textDocument: {
        uri: "file:///notebook.py",
        languageId: "python",
        version: 1,
        text: "value = 1",
      },
    };
    const closeParams: LSP.DidCloseTextDocumentParams = {
      textDocument: { uri: "file:///notebook.py" },
    };
    const saveParams: LSP.DidSaveTextDocumentParams = {
      textDocument: { uri: "file:///notebook.py" },
      text: "value = 1",
    };

    await expect(client.textDocumentDidOpen(openParams)).resolves.toBe(true);
    await client.textDocumentDidClose(closeParams);
    await client.textDocumentDidSave(saveParams);

    for (const child of [first, second]) {
      expect(child.textDocumentDidOpen).toHaveBeenCalledWith(openParams);
      expect(child.textDocumentDidClose).toHaveBeenCalledWith(closeParams);
      expect(child.textDocumentDidSave).toHaveBeenCalledWith(saveParams);
    }
  });

  it("merges diagnostics across clients without letting empty publishes overwrite other servers", () => {
    const listeners = new Map<
      ILanguageServerClient,
      (n: {
        jsonrpc: "2.0";
        id?: null | undefined;
        method: "textDocument/publishDiagnostics";
        params: LSP.PublishDiagnosticsParams;
      }) => void
    >();

    const first = createClient();
    const second = createClient();
    for (const child of [first, second]) {
      child.onNotification.mockImplementation((cb) => {
        listeners.set(child, cb);
        return () => listeners.delete(child);
      });
    }

    const client = new FederatedLanguageServerClient([first, second]);
    const received: LSP.PublishDiagnosticsParams[] = [];
    const unsubscribe = client.onNotification((n) => {
      received.push(n.params);
    });

    const uri = "file:///cell1";
    const tyDiag: LSP.Diagnostic = {
      range: {
        start: { line: 0, character: 0 },
        end: { line: 0, character: 5 },
      },
      message: "invalid-parameter-default",
      severity: 1,
      source: "ty",
    };
    const ruffDiag: LSP.Diagnostic = {
      range: {
        start: { line: 1, character: 0 },
        end: { line: 1, character: 3 },
      },
      message: "F401 unused import",
      severity: 2,
      source: "ruff",
    };

    // ty reports a diagnostic (at a higher per-client version)
    listeners.get(first)?.({
      jsonrpc: "2.0",
      method: "textDocument/publishDiagnostics",
      params: { uri, version: 5, diagnostics: [tyDiag] },
    });

    // pylsp/ruff reports empty diagnostics at a lower per-client version
    listeners.get(second)?.({
      jsonrpc: "2.0",
      method: "textDocument/publishDiagnostics",
      params: { uri, version: 1, diagnostics: [] },
    });

    expect(received).toHaveLength(2);
    expect(received[0].diagnostics).toEqual([tyDiag]);
    expect(received[1].diagnostics).toEqual([tyDiag]);
    expect(received[1].version).toBeGreaterThan(received[0].version!);

    // pylsp/ruff now reports its own diagnostic
    listeners.get(second)?.({
      jsonrpc: "2.0",
      method: "textDocument/publishDiagnostics",
      params: { uri, version: 2, diagnostics: [ruffDiag] },
    });

    expect(received).toHaveLength(3);
    expect(received[2].diagnostics).toEqual([tyDiag, ruffDiag]);
    expect(received[2].version).toBeGreaterThan(received[1].version!);

    // ty clears its diagnostic; ruff diagnostic should remain
    listeners.get(first)?.({
      jsonrpc: "2.0",
      method: "textDocument/publishDiagnostics",
      params: { uri, version: 6, diagnostics: [] },
    });

    expect(received).toHaveLength(4);
    expect(received[3].diagnostics).toEqual([ruffDiag]);
    expect(received[3].version).toBeGreaterThan(received[2].version!);

    // ruff clears its diagnostic; now all diagnostics for the cell are cleared
    listeners.get(second)?.({
      jsonrpc: "2.0",
      method: "textDocument/publishDiagnostics",
      params: { uri, version: 3, diagnostics: [] },
    });

    expect(received).toHaveLength(5);
    expect(received[4].diagnostics).toEqual([]);
    expect(received[4].version).toBeGreaterThan(received[3].version!);

    unsubscribe();
    expect(listeners.size).toBe(0);
  });

  it("clears cached diagnostics for a document when it is closed", async () => {
    const listeners = new Map<
      ILanguageServerClient,
      (n: {
        jsonrpc: "2.0";
        id?: null | undefined;
        method: "textDocument/publishDiagnostics";
        params: LSP.PublishDiagnosticsParams;
      }) => void
    >();

    const first = createClient();
    const second = createClient();
    for (const child of [first, second]) {
      child.onNotification.mockImplementation((cb) => {
        listeners.set(child, cb);
        return () => listeners.delete(child);
      });
    }

    const client = new FederatedLanguageServerClient([first, second]);
    const received: LSP.PublishDiagnosticsParams[] = [];
    client.onNotification((n) => {
      received.push(n.params);
    });

    const uri = "file:///cell1";
    const diag: LSP.Diagnostic = {
      range: {
        start: { line: 0, character: 0 },
        end: { line: 0, character: 1 },
      },
      message: "old error",
    };

    listeners.get(first)?.({
      jsonrpc: "2.0",
      method: "textDocument/publishDiagnostics",
      params: { uri, version: 1, diagnostics: [diag] },
    });

    await client.textDocumentDidClose({ textDocument: { uri } });

    listeners.get(second)?.({
      jsonrpc: "2.0",
      method: "textDocument/publishDiagnostics",
      params: { uri, version: 1, diagnostics: [] },
    });

    expect(received).toHaveLength(2);
    expect(received[1].diagnostics).toEqual([]);
  });
});
