/* Copyright 2026 Marimo. All rights reserved. */

import { forEachDiagnostic } from "@codemirror/lint";
import { EditorView } from "@codemirror/view";
import {
  type LanguageServerClient,
  languageServerWithClient,
} from "@marimo-team/codemirror-languageserver";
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

function createPublisher() {
  const client = createClient();
  const listeners = new Set<
    Parameters<ILanguageServerClient["onNotification"]>[0]
  >();
  client.onNotification.mockImplementation((listener) => {
    listeners.add(listener);
    return () => listeners.delete(listener);
  });
  return {
    client,
    publish(
      uri: string,
      version: number | undefined,
      diagnostics: LSP.Diagnostic[],
    ) {
      for (const listener of listeners) {
        listener({
          jsonrpc: "2.0",
          method: "textDocument/publishDiagnostics",
          params: { uri, version, diagnostics },
        });
      }
    },
  };
}

describe("federated diagnostics", () => {
  const uri = "file:///cell";
  const other = "file:///other";
  const error: LSP.Diagnostic = {
    message: "invalid-parameter-default",
    range: {
      start: { line: 0, character: 1 },
      end: { line: 0, character: 2 },
    },
  };
  const warning = { ...error, message: "unused import" };

  function setup() {
    const ty = createPublisher();
    const pylsp = createPublisher();
    const client = new FederatedLanguageServerClient([ty.client, pylsp.client]);
    const updates: LSP.PublishDiagnosticsParams[] = [];
    const dispose = client.onNotification(({ params }) => updates.push(params));
    return { ty, pylsp, client, updates, dispose };
  }

  it("replaces only the publishing server's diagnostics and advances the editor version", () => {
    const { ty, pylsp, updates } = setup();
    ty.publish(uri, 10, [error]);
    pylsp.publish(uri, 1, []);
    pylsp.publish(uri, 2, [warning]);
    ty.publish(uri, 10, [warning]);
    ty.publish(uri, 11, []);
    pylsp.publish(uri, 3, []);

    expect(updates.map((update) => update.diagnostics)).toEqual([
      [error],
      [error],
      [error, warning],
      [warning, warning],
      [warning],
      [],
    ]);
    for (const [index, update] of updates.entries()) {
      expect(update.version).toBeGreaterThan(updates[index - 1]?.version ?? 0);
    }
  });

  it("does not replay a pre-edit range when another server clears", async ({
    onTestFinished,
  }) => {
    const ty = createPublisher();
    const pylsp = createPublisher();
    const client = new FederatedLanguageServerClient(
      [ty.client, pylsp.client],
      uri,
    );
    const view = new EditorView({
      doc: "x = bad",
      extensions: languageServerWithClient({
        client: client as unknown as LanguageServerClient,
        documentUri: uri,
        diagnosticsEnabled: true,
        sendIncrementalChanges: false,
      }),
    });
    onTestFinished(() => view.destroy());
    function markedText() {
      const marked: string[] = [];
      forEachDiagnostic(view.state, (_, from, to) => {
        marked.push(view.state.sliceDoc(from, to));
      });
      return marked;
    }

    await vi.waitFor(() =>
      expect(ty.client.textDocumentDidOpen).toHaveBeenCalled(),
    );
    ty.publish(uri, 5, [
      {
        message: "Unresolved name",
        range: {
          start: { line: 0, character: 4 },
          end: { line: 0, character: 7 },
        },
      },
    ]);
    await vi.waitFor(() => expect(markedText()).toEqual(["bad"]));

    view.dispatch({ changes: { from: 0, insert: "y = 123\n" } });
    expect(markedText()).toEqual(["bad"]);
    pylsp.publish(uri, 1, []);
    await vi.waitFor(() => expect(markedText()).toEqual([]));
  });

  it("invalidates only the edited URI and retains server version watermarks", async () => {
    const { ty, pylsp, client, updates } = setup();
    ty.publish(uri, 5, [error]);
    ty.publish(other, 3, [warning]);
    await client.textDocumentDidChange({
      textDocument: { uri, version: 1 },
      contentChanges: [{ text: "changed" }],
    });
    ty.publish(uri, 4, [error]);
    pylsp.publish(uri, 1, []);
    pylsp.publish(other, 1, []);
    ty.publish(uri, 6, [warning]);
    expect(updates.slice(2).map((update) => update.diagnostics)).toEqual([
      [],
      [warning],
      [warning],
    ]);
  });

  it("rejects stale updates independently for each server and URI", () => {
    const { ty, pylsp, updates } = setup();
    ty.publish(uri, 8, [error]);
    ty.publish(other, 2, [warning]);
    ty.publish(uri, 7, []);
    pylsp.publish(uri, 1, [warning]);
    ty.publish(other, 3, []);
    ty.publish(other, 2, [error]);

    expect(updates.map(({ uri, diagnostics }) => [uri, diagnostics])).toEqual([
      [uri, [error]],
      [other, [warning]],
      [uri, [error, warning]],
      [other, []],
    ]);
  });

  it("forgets closed documents and releases subscriptions on disposal", async () => {
    const { ty, pylsp, client, updates, dispose } = setup();
    ty.publish(uri, 5, [error]);
    ty.publish(other, 5, [warning]);
    await client.textDocumentDidClose({ textDocument: { uri } });
    ty.publish(uri, 1, []);
    pylsp.publish(other, 1, []);
    expect(updates.slice(2).map((update) => update.diagnostics)).toEqual([
      [],
      [warning],
    ]);

    dispose();
    ty.publish(uri, 6, [error]);
    pylsp.publish(other, 6, []);
    expect(updates).toHaveLength(4);
    const fresh: LSP.Diagnostic[][] = [];
    client.onNotification(({ params }) => fresh.push(params.diagnostics));
    pylsp.publish(other, 1, []);
    expect(fresh).toEqual([[]]);
  });

  it("only forwards the editor's URI and accepts unversioned peers", async () => {
    const ty = createPublisher();
    const pylsp = createPublisher();
    const client = new FederatedLanguageServerClient(
      [ty.client, pylsp.client],
      uri,
    );
    const updates: LSP.Diagnostic[][] = [];
    client.onNotification(({ params }) => updates.push(params.diagnostics));
    ty.publish(other, 1, [warning]);
    ty.publish(uri, 2, [error]);
    pylsp.publish(uri, undefined, [warning]);
    pylsp.publish(uri, undefined, []);
    await client.close();
    ty.publish(uri, 3, []);
    expect(updates).toEqual([[error], [error, warning], [error]]);
  });

  it("passes through a single server's notifications unchanged", () => {
    const ty = createPublisher();
    const client = new FederatedLanguageServerClient([ty.client]);
    const listener = vi.fn();
    client.onNotification(listener);
    ty.publish(uri, 42, [error]);
    expect(listener).toHaveBeenCalledWith({
      jsonrpc: "2.0",
      method: "textDocument/publishDiagnostics",
      params: { uri, version: 42, diagnostics: [error] },
    });
  });
});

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
});
