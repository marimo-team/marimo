/* Copyright 2026 Marimo. All rights reserved. */

import type * as LSP from "vscode-languageserver-protocol";
import { Objects } from "@/utils/objects";
import type { ILanguageServerClient, RoutableLspMethod } from "./types";
import { getLspDocumentUri } from "./utils";

function removeFalseyValues<T extends object>(obj: T): T {
  return Objects.filter(obj, (value) => value !== false && value !== null) as T;
}

function mergeDictsIgnoreFalsey<T extends object>(dicts: T[]): T {
  const filteredDicts = dicts.map(removeFalseyValues);
  return Object.assign({}, ...filteredDicts);
}

interface PublishDiagnosticsNotification {
  jsonrpc: "2.0";
  id?: null | undefined;
  method: "textDocument/publishDiagnostics";
  params: LSP.PublishDiagnosticsParams;
}

type NotificationListener = (n: PublishDiagnosticsNotification) => void;

export class FederatedLanguageServerClient implements ILanguageServerClient {
  private readonly clients: ILanguageServerClient[] = [];
  private readonly diagnosticsByUri = new Map<
    string,
    Map<ILanguageServerClient, LSP.Diagnostic[]>
  >();
  private diagnosticsVersion = 0;
  private readonly notificationListeners = new Set<NotificationListener>();
  private childUnsubscribes: (() => boolean)[] = [];
  public readonly documentUri: string;

  public constructor(clients: ILanguageServerClient[]) {
    this.clients = clients;
    this.documentUri = getLspDocumentUri();
  }

  public onNotification(listener: NotificationListener): () => boolean {
    this.notificationListeners.add(listener);
    if (this.childUnsubscribes.length === 0) {
      this.childUnsubscribes = this.clients.map((client) =>
        client.onNotification((notification) =>
          this.handleNotification(client, notification),
        ),
      );
    }
    return () => {
      const removed = this.notificationListeners.delete(listener);
      if (this.notificationListeners.size === 0) {
        this.unsubscribeChildren();
      }
      return removed;
    };
  }

  private unsubscribeChildren(): void {
    for (const unsubscribe of this.childUnsubscribes) {
      unsubscribe();
    }
    this.childUnsubscribes = [];
  }

  private handleNotification(
    sourceClient: ILanguageServerClient,
    notification: PublishDiagnosticsNotification,
  ): void {
    if (notification.method !== "textDocument/publishDiagnostics") {
      for (const listener of this.notificationListeners) {
        listener(notification);
      }
      return;
    }

    const { uri, diagnostics } = notification.params;
    let perClient = this.diagnosticsByUri.get(uri);
    if (!perClient) {
      perClient = new Map();
      this.diagnosticsByUri.set(uri, perClient);
    }
    perClient.set(sourceClient, diagnostics);

    const mergedDiagnostics: LSP.Diagnostic[] = [];
    for (const client of this.clients) {
      const clientDiagnostics = perClient.get(client);
      if (clientDiagnostics) {
        mergedDiagnostics.push(...clientDiagnostics);
      }
    }

    if (mergedDiagnostics.length === 0) {
      this.diagnosticsByUri.delete(uri);
    }

    const mergedNotification: PublishDiagnosticsNotification = {
      ...notification,
      params: {
        ...notification.params,
        version: ++this.diagnosticsVersion,
        diagnostics: mergedDiagnostics,
      },
    };

    for (const listener of this.notificationListeners) {
      listener(mergedNotification);
    }
  }

  public get clientCapabilities(): LSP.ClientCapabilities | undefined {
    const capabilities = this.clients
      .map((client) => {
        if (client.clientCapabilities) {
          if (typeof client.clientCapabilities === "function") {
            return client.clientCapabilities({});
          }
          return client.clientCapabilities;
        }
        return undefined;
      })
      .filter((c): c is LSP.ClientCapabilities => c != null);

    return mergeDictsIgnoreFalsey<LSP.ClientCapabilities>(capabilities);
  }

  public get ready(): boolean {
    return this.clients.some((client) => client.ready);
  }

  public set ready(value: boolean) {
    this.clients.forEach((client) => {
      client.ready = value;
    });
  }

  public get capabilities(): LSP.ServerCapabilities | null {
    const capabilities = this.clients
      .map((client) => client.capabilities)
      .filter((c): c is LSP.ServerCapabilities => c !== null);
    return mergeDictsIgnoreFalsey<LSP.ServerCapabilities>(capabilities);
  }

  public set capabilities(value: LSP.ServerCapabilities) {
    this.clients.forEach((client) => {
      client.capabilities = value;
    });
  }

  public get initializePromise(): Promise<void> {
    return this.clients[0].initializePromise;
  }

  public set initializePromise(value: Promise<void>) {
    this.clients.forEach((client) => {
      client.initializePromise = value;
    });
  }

  private firstWithMethod(
    method: RoutableLspMethod,
  ): ILanguageServerClient | undefined {
    return this.clients.find((client) => client.hasCapability(method));
  }

  private clientsWithMethod(
    method: RoutableLspMethod,
  ): ILanguageServerClient[] {
    return this.clients.filter((client) => client.hasCapability(method));
  }

  public hasCapability(method: string): boolean {
    return this.clients.some((client) => client.hasCapability(method));
  }

  public async initialize(): Promise<void> {
    await Promise.all(this.clients.map((client) => client.initialize()));
  }

  public async close(): Promise<void> {
    this.diagnosticsByUri.clear();
    this.unsubscribeChildren();
    this.notificationListeners.clear();
    await Promise.all(this.clients.map((client) => client.close()));
  }

  public async textDocumentDidChange(
    params: LSP.DidChangeTextDocumentParams,
  ): Promise<void> {
    await Promise.all(
      this.clients.map((client) => client.textDocumentDidChange(params)),
    );
  }

  public async completionItemResolve(
    item: LSP.CompletionItem,
  ): Promise<LSP.CompletionItem> {
    const client = this.firstWithMethod("textDocument/completion");
    if (client) {
      return client.completionItemResolve(item);
    }
    return item;
  }

  public async textDocumentCodeAction(
    params: LSP.CodeActionParams,
  ): Promise<(LSP.Command | LSP.CodeAction)[] | null> {
    const client = this.firstWithMethod("textDocument/codeAction");
    if (client) {
      return client.textDocumentCodeAction(params);
    }
    return null;
  }

  public async codeActionResolve(
    action: LSP.CodeAction,
  ): Promise<LSP.CodeAction> {
    const client = this.firstWithMethod("textDocument/codeAction");
    return client ? client.codeActionResolve(action) : action;
  }

  public async textDocumentRename(
    params: LSP.RenameParams,
  ): Promise<LSP.WorkspaceEdit | null> {
    const client = this.firstWithMethod("textDocument/rename");
    if (client) {
      return client.textDocumentRename(params);
    }
    return null;
  }

  public async textDocumentPrepareRename(
    params: LSP.PrepareRenameParams,
  ): Promise<LSP.PrepareRenameResult | null> {
    const client = this.firstWithMethod("textDocument/prepareRename");
    if (client) {
      return client.textDocumentPrepareRename(params);
    }
    return null;
  }

  public async textDocumentSignatureHelp(
    params: LSP.SignatureHelpParams,
  ): Promise<LSP.SignatureHelp | null> {
    const client = this.firstWithMethod("textDocument/signatureHelp");
    if (client) {
      return client.textDocumentSignatureHelp(params);
    }
    return null;
  }

  // Merge completions from all clients
  public async textDocumentCompletion(
    params: LSP.CompletionParams,
  ): Promise<LSP.CompletionList | LSP.CompletionItem[] | null> {
    const clients = this.clientsWithMethod("textDocument/completion");
    const results = await Promise.allSettled(
      clients.map((client) => client.textDocumentCompletion(params)),
    );

    return mergeCompletions(results);
  }

  public async textDocumentDefinition(
    params: LSP.DefinitionParams,
  ): Promise<LSP.Definition | LSP.LocationLink[] | null> {
    const client = this.firstWithMethod("textDocument/definition");
    if (client) {
      return client.textDocumentDefinition(params);
    }
    return null;
  }

  public async textDocumentDidOpen(
    params: LSP.DidOpenTextDocumentParams,
  ): Promise<boolean> {
    const results = await Promise.all(
      this.clients.map((client) => client.textDocumentDidOpen(params)),
    );

    return results.some((result) => result !== false);
  }

  public async textDocumentDidClose(
    params: LSP.DidCloseTextDocumentParams,
  ): Promise<void> {
    this.diagnosticsByUri.delete(params.textDocument.uri);
    await Promise.all(
      this.clients.map((client) => client.textDocumentDidClose(params)),
    );
  }

  public async textDocumentWillSave(
    params: LSP.WillSaveTextDocumentParams,
  ): Promise<void> {
    await Promise.all(
      this.clients.map((client) => client.textDocumentWillSave(params)),
    );
  }

  public async textDocumentWillSaveWaitUntil(
    params: LSP.WillSaveTextDocumentParams,
  ): Promise<LSP.TextEdit[] | null> {
    // This blocks the save, so query concurrently rather than paying the sum of
    // the servers' latencies. The earliest client that returned edits still
    // wins, so the result doesn't depend on who answers first.
    const results = await Promise.allSettled(
      this.clients.map((client) =>
        client.textDocumentWillSaveWaitUntil(params),
      ),
    );

    for (const result of results) {
      if (result.status === "fulfilled" && result.value?.length) {
        return result.value;
      }
    }
    return null;
  }

  public async textDocumentDidSave(
    params: LSP.DidSaveTextDocumentParams,
  ): Promise<void> {
    await Promise.all(
      this.clients.map((client) => client.textDocumentDidSave(params)),
    );
  }

  public async textDocumentHover(params: LSP.HoverParams): Promise<LSP.Hover> {
    for (const client of this.clients) {
      if (!client.hasCapability("textDocument/hover")) {
        continue;
      }
      const result = await client.textDocumentHover(params);
      if (result) {
        return result;
      }
    }
    return { contents: [] };
  }
}

function mergeCompletions(
  results: PromiseSettledResult<
    LSP.CompletionList | LSP.CompletionItem[] | null
  >[],
): LSP.CompletionList {
  const completions: LSP.CompletionItem[] = [];
  let isIncomplete = false;

  for (const result of results) {
    if (result.status === "fulfilled") {
      const res = result.value;
      if (res == null) {
        continue;
      }

      if (Array.isArray(res)) {
        completions.push(...res);
      }

      if ("items" in res) {
        completions.push(...res.items);
        isIncomplete = isIncomplete || res.isIncomplete;
      }
    }
  }

  return { items: completions, isIncomplete };
}
