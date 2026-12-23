/* Copyright 2026 Marimo. All rights reserved. */
import { resetEditorAtom } from "@/core/cells/cells";
import { editorFixtureAtom } from "@/__mocks__/editor";

import type { components } from "@marimo-team/marimo-api";
import { Deferred } from "@/utils/Deferred";
import { createStore } from "jotai";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { requestId, uiElementId, widgetModelId } from "@/__tests__/branded";

import { islandsPendingSessionsAtom } from "@/core/islands/state";

type Base64String = components["schemas"]["Base64String"];
interface TestIslandApp {
  id: string;
  payloadBacked?: boolean;
  cells: { code: string; idx: number; output: string }[];
}
interface TestExportContext {
  trusted: true;
  notebookCode?: string;
}

// Mock browser APIs before any imports
vi.stubGlobal(
  "Worker",
  // vitest 4 requires a `function` (not an arrow) for mocks called with `new`
  vi.fn(function () {
    return {
      addEventListener: vi.fn(),
      postMessage: vi.fn(),
      terminate: vi.fn(),
    };
  }),
);

// Create a mock URL class that works as a constructor
class MockURL {
  public href: string;
  public constructor(url: string, base?: string | URL) {
    this.href = base ? `${base}/${url}` : url;
  }
  public static createObjectURL = vi.fn(() => "blob:mock-url");
  public static revokeObjectURL = vi.fn();
}
vi.stubGlobal("URL", MockURL);

// Mock the worker RPC before importing the bridge
const {
  mockBridge,
  mockLoadPackages,
  mockWhenInitialized,
  mockNotebookCall,
  mockReplaceSessionRequest,
  mockStopSessionRequest,
  mockStartSessionRequest,
  mockMessageListeners,
  mockStoreSet,
  mockParseMarimoIslandApps,
  mockCreateMarimoFile,
  mockGetMarimoExportContext,
} = vi.hoisted(() => ({
  mockBridge: vi.fn(),
  mockLoadPackages: vi.fn(),
  mockWhenInitialized: vi.fn<() => Promise<void>>(() => Promise.resolve()),
  mockNotebookCall: vi.fn(),
  mockReplaceSessionRequest: vi.fn(),
  mockStopSessionRequest: vi.fn(),
  mockStartSessionRequest: vi.fn(),
  mockMessageListeners: new Map<string, (payload: never) => void>(),
  mockStoreSet: vi.fn(),
  mockParseMarimoIslandApps: vi.fn<
    (
      root?: Document | Element,
      options?: { materialize?: boolean },
    ) => TestIslandApp[]
  >(() => []),
  mockCreateMarimoFile: vi.fn(),
  mockGetMarimoExportContext: vi.fn<() => TestExportContext | undefined>(
    () => undefined,
  ),
}));

vi.mock("@/core/wasm/rpc", () => ({
  getWorkerRPC: () => ({
    proxy: {
      request: {
        bridge: mockBridge,
        loadPackages: mockLoadPackages,
        whenInitialized: mockWhenInitialized,
        notebookCall: mockNotebookCall,
        replaceSession: mockReplaceSessionRequest,
        startSession: mockStartSessionRequest,
        stopSession: mockStopSessionRequest,
      },
    },
    addMessageListener: vi.fn(
      (name: string, listener: (payload: never) => void) => {
        mockMessageListeners.set(name, listener);
      },
    ),
  }),
}));

// Mock the parse module to avoid DOM dependencies
vi.mock("../parse", () => ({
  parseMarimoIslandApps: mockParseMarimoIslandApps,
  createMarimoFile: mockCreateMarimoFile,
}));

// Mock uuid to have predictable tokens
vi.mock("@/utils/uuid", () => ({
  generateUUID: () => "test-uuid-12345",
}));

vi.mock("@/core/static/export-context", () => ({
  getMarimoExportContext: mockGetMarimoExportContext,
}));

// Mock getMarimoVersion
vi.mock("@/core/meta/globals", () => ({
  getMarimoVersion: () => "0.0.0-test",
}));

// Mock the jotai store
vi.mock("@/core/state/jotai", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/core/state/jotai")>()),
  store: {
    get: vi.fn(),
    set: mockStoreSet,
  },
}));

// Now import the bridge class
import { IslandsPyodideBridge } from "../bridge";

describe("IslandsPyodideBridge", () => {
  let bridge: IslandsPyodideBridge;

  beforeEach(() => {
    vi.clearAllMocks();
    mockParseMarimoIslandApps.mockReturnValue([]);
    mockCreateMarimoFile.mockReset();
    mockGetMarimoExportContext.mockReturnValue(undefined);
    mockMessageListeners.clear();
    bridge = new IslandsPyodideBridge();
  });

  function signalWorkerReady() {
    const listener = mockMessageListeners.get("ready");
    if (!listener) {
      throw new Error("Missing worker ready listener");
    }
    listener({} as never);
  }

  function app(id = "app-1"): TestIslandApp {
    return {
      id,
      cells: [{ code: "x = 1", idx: 0, output: "<div>1</div>" }],
    };
  }

  function setSingleApp(file = "generated app 1", appId = "app-1") {
    mockParseMarimoIslandApps.mockReturnValue([app(appId)]);
    mockCreateMarimoFile.mockReturnValue(file);
  }

  function mockSingleApp(file = "generated app 1", appId = "app-1") {
    setSingleApp(file, appId);
    signalWorkerReady();
  }

  function sendSlider() {
    return bridge.sendComponentValues({
      objectIds: [uiElementId("slider-1")],
      values: [2],
    });
  }

  function sendNotebookEvent(sessionGeneration: number, frame: unknown) {
    const listener = mockMessageListeners.get("notebookEvent");
    if (!listener) {
      throw new Error("Missing notebook event listener");
    }
    listener({ event: JSON.stringify(frame), sessionGeneration } as never);
  }

  /** Send a notification and return the call the consumer should receive. */
  function sendKernelMessage(sessionGeneration: number) {
    const notification = { op: "reload" };
    sendNotebookEvent(sessionGeneration, {
      event: "marimo",
      data: { marimo: notification },
    });
    return [notification];
  }

  async function initializeSingleApp() {
    mockSingleApp();
    await bridge.initializeApps();
  }

  describe("app initialization", () => {
    it("should prefer trusted export notebook code when there is exactly one reactive app", async () => {
      mockParseMarimoIslandApps.mockReturnValue([app()]);
      mockGetMarimoExportContext.mockReturnValue({
        trusted: true,
        notebookCode:
          "import marimo\napp = marimo.App()\n@app.cell\ndef __():\n    x = 1\n    return",
      });

      signalWorkerReady();
      await bridge.initializeApps();

      expect(mockCreateMarimoFile).not.toHaveBeenCalled();
      expect(mockStartSessionRequest).toHaveBeenCalledWith({
        appId: "app-1",
        code: "import marimo\napp = marimo.App()\n@app.cell\ndef __():\n    x = 1\n    return",
        sessionGeneration: 1,
      });
    });

    it("should ignore trusted export notebook code for a payload-backed app", async () => {
      const payloadApp = { ...app(), payloadBacked: true };
      mockParseMarimoIslandApps.mockReturnValue([payloadApp]);
      mockGetMarimoExportContext.mockReturnValue({
        trusted: true,
        notebookCode: "full notebook should be ignored",
      });
      mockCreateMarimoFile.mockReturnValue("generated payload app");

      signalWorkerReady();
      await bridge.initializeApps();

      expect(mockCreateMarimoFile).toHaveBeenCalledWith(payloadApp);
      expect(mockStartSessionRequest).toHaveBeenCalledWith({
        appId: "app-1",
        code: "generated payload app",
        sessionGeneration: 1,
      });
    });

    it("should keep synthesized per-app files for multiple reactive apps even when export context exists", async () => {
      mockParseMarimoIslandApps.mockReturnValue([app(), app("app-2")]);
      mockGetMarimoExportContext.mockReturnValue({
        trusted: true,
        notebookCode: "full notebook should be ignored",
      });
      mockCreateMarimoFile
        .mockReturnValueOnce("generated app 1")
        .mockReturnValueOnce("generated app 2");

      signalWorkerReady();
      await bridge.initializeApps();

      expect(mockCreateMarimoFile).toHaveBeenCalledTimes(2);
      expect(mockStartSessionRequest).toHaveBeenNthCalledWith(1, {
        appId: "app-1",
        code: "generated app 1",
        sessionGeneration: 1,
      });
      expect(mockStartSessionRequest).toHaveBeenNthCalledWith(2, {
        appId: "app-2",
        code: "generated app 2",
        sessionGeneration: 2,
      });
      expect(mockStoreSet).toHaveBeenCalledWith(
        islandsPendingSessionsAtom,
        new Set([1, 2]),
      );

      await sendSlider();
      await bridge.stopSession();

      expect(mockReplaceSessionRequest).not.toHaveBeenCalled();
      expect(mockStopSessionRequest).not.toHaveBeenCalled();
      expect(mockBridge).toHaveBeenCalledWith({
        appId: "app-1",
        functionName: "put_control_request",
        payload: {
          objectIds: ["slider-1"],
          token: "test-uuid-12345",
          type: "update-ui-element",
          values: [2],
        },
        sessionGeneration: 1,
      });
    });

    it("should synthesize a file for a single app when no trusted export context is present", async () => {
      setSingleApp();

      signalWorkerReady();
      await bridge.initializeApps();

      expect(mockCreateMarimoFile).toHaveBeenCalledTimes(1);
      expect(mockStartSessionRequest).toHaveBeenCalledWith({
        appId: "app-1",
        code: "generated app 1",
        sessionGeneration: 1,
      });
    });
  });

  describe("app lifecycle", () => {
    it("waits for every island session to finish initializing", async () => {
      const store = createStore();
      bridge = new IslandsPyodideBridge({ store });
      mockParseMarimoIslandApps.mockReturnValue([app(), app("app-2")]);
      signalWorkerReady();
      const first = new Deferred<void>();
      const second = new Deferred<void>();
      mockWhenInitialized
        .mockReturnValueOnce(first.promise)
        .mockReturnValueOnce(second.promise);
      await bridge.initializeApps();
      expect(store.get(islandsPendingSessionsAtom)).toEqual(new Set([1, 2]));
      second.resolve();
      await second.promise;
      expect(store.get(islandsPendingSessionsAtom)).toEqual(new Set([1]));
      first.resolve();
      await first.promise;
      expect(store.get(islandsPendingSessionsAtom)).toEqual(new Set());
    });

    it("ignores messages after a session yields ownership", async () => {
      const consumeMessage = vi.fn();
      bridge.consumeNotifications(consumeMessage);
      mockSingleApp();
      await bridge.initializeApps();

      const firstMessage = sendKernelMessage(1);
      let finishReplacement!: () => void;
      mockReplaceSessionRequest.mockReturnValueOnce(
        new Promise<void>((resolve) => {
          finishReplacement = resolve;
        }),
      );
      setSingleApp("generated app 2");
      const replacement = bridge.initializeApps();
      await vi.waitFor(() =>
        expect(mockReplaceSessionRequest).toHaveBeenCalledOnce(),
      );
      sendKernelMessage(1);
      const currentMessage = sendKernelMessage(2);

      expect(consumeMessage.mock.calls).toEqual([firstMessage, currentMessage]);

      finishReplacement();
      await replacement;
    });

    it("restores message ownership when replacement fails", async () => {
      const consumeMessage = vi.fn();
      bridge.consumeNotifications(consumeMessage);
      mockSingleApp();
      await bridge.initializeApps();
      mockReplaceSessionRequest.mockRejectedValueOnce(
        new Error("replacement failed"),
      );
      setSingleApp("generated app 2");

      await expect(bridge.initializeApps()).rejects.toThrow(
        "replacement failed",
      );
      const previousMessage = sendKernelMessage(1);
      sendKernelMessage(2);

      expect(consumeMessage.mock.calls).toEqual([previousMessage]);
    });

    it("ignores messages while their session is stopping", async () => {
      const consumeMessage = vi.fn();
      bridge.consumeNotifications(consumeMessage);
      mockSingleApp();
      await bridge.initializeApps();
      let finishStop!: () => void;
      mockStopSessionRequest.mockReturnValueOnce(
        new Promise<void>((resolve) => {
          finishStop = resolve;
        }),
      );

      const stop = bridge.stopSession();
      await vi.waitFor(() =>
        expect(mockStopSessionRequest).toHaveBeenCalledOnce(),
      );
      sendKernelMessage(1);

      expect(consumeMessage).not.toHaveBeenCalled();

      finishStop();
      await stop;
    });

    it("forwards messages from every app in a multi-app document", async () => {
      const consumeMessage = vi.fn();
      bridge.consumeNotifications(consumeMessage);
      mockParseMarimoIslandApps.mockReturnValue([app(), app("app-2")]);
      mockCreateMarimoFile
        .mockReturnValueOnce("generated app 1")
        .mockReturnValueOnce("generated app 2");
      signalWorkerReady();

      await bridge.initializeApps();
      const firstMessage = sendKernelMessage(1);
      const secondMessage = sendKernelMessage(2);
      sendKernelMessage(3);

      expect(consumeMessage.mock.calls).toEqual([firstMessage, secondMessage]);
    });

    it("delivers only the notebook stream's marimo notifications", async () => {
      const consumeMessage = vi.fn();
      bridge.consumeNotifications(consumeMessage);
      await initializeSingleApp();
      sendNotebookEvent(1, { event: "ready", id: "3", data: {} });
      const notification = sendKernelMessage(1);

      expect(consumeMessage.mock.calls).toEqual([notification]);
    });

    it("logs live stdout and stderr from other active apps under the owning cell", async () => {
      const store = createStore();
      bridge = new IslandsPyodideBridge({ store });
      mockParseMarimoIslandApps.mockReturnValue([app(), app("app-2")]);
      mockCreateMarimoFile
        .mockReturnValueOnce("first")
        .mockReturnValueOnce("second");
      signalWorkerReady();
      await bridge.initializeApps();
      const handlers = { open: vi.fn(), message: vi.fn() };
      void bridge.notebookBackend.transport(
        { signal: new AbortController().signal, cursor: null },
        handlers,
      );
      const record = {
        event: "execution",
        data: {
          execution: { ...MockExecutions.running("c2"), id: "e1" },
        },
      };
      const write = (name: "stdout" | "stderr", text: string, seq = 0) => ({
        event: "console",
        data: {
          console: {
            id: text,
            execution_id: "e1",
            seq,
            content: { kind: "text", stream: name, text },
          },
        },
      });
      sendNotebookEvent(2, record);
      sendNotebookEvent(2, write("stdout", "snapshot"));
      sendNotebookEvent(2, { ...write("stdout", "hello"), id: "1" });
      sendNotebookEvent(2, { ...write("stderr", "warning", 1), id: "2" });
      sendNotebookEvent(2, {
        event: "execution.removed",
        data: { id: "e1" },
        id: "3",
      });
      sendNotebookEvent(2, { ...write("stdout", "retired", 2), id: "4" });
      sendNotebookEvent(3, { ...write("stdout", "inactive"), id: "3" });
      const managed = { ...write("stdout", "managed"), id: "4" };
      sendNotebookEvent(1, managed);
      expect(handlers.message.mock.calls).toEqual([[managed]]);
      expect(
        store
          .get(editorFixtureAtom)
          .cellLogs.flat()
          .map(({ level, message, source }) => [level, message, source]),
      ).toEqual([
        ["stdout", "hello", { type: "cell", cellId: "c2" }],
        ["stderr", "warning", { type: "cell", cellId: "c2" }],
      ]);
    });

    it("forwards the managed session's host events to the notebook stream", async () => {
      await initializeSingleApp();
      const handlers = { open: vi.fn(), message: vi.fn() };
      void bridge.notebookBackend.transport(
        { signal: new AbortController().signal, cursor: null },
        handlers,
      );
      expect(handlers.open).toHaveBeenCalledOnce();

      const cell = { event: "cell", id: "1", data: { cell: { id: "c1" } } };
      sendNotebookEvent(1, cell);
      sendNotebookEvent(2, { event: "ready", id: "2", data: {} });
      sendKernelMessage(1);

      expect(handlers.message.mock.calls).toEqual([[cell]]);
    });

    it("resets the notebook stream when the managed session is replaced or stopped", async () => {
      await initializeSingleApp();
      const handlers = { open: vi.fn(), message: vi.fn() };
      void bridge.notebookBackend.transport(
        { signal: new AbortController().signal, cursor: null },
        handlers,
      );

      mockSingleApp("generated app 2");
      await bridge.initializeApps();
      const ready = { event: "ready", id: "2", data: {} };
      sendNotebookEvent(1, { event: "ready", id: "1", data: {} });
      sendNotebookEvent(2, ready);
      await bridge.stopSession("app-1");

      expect(handlers.message.mock.calls).toEqual([
        [{ event: "reset", data: {} }],
        [ready],
        [{ event: "reset", data: {} }],
      ]);
    });

    it("holds controls until the first app session is ready", async () => {
      setSingleApp();

      const initialization = bridge.initializeApps();
      const control = sendSlider();
      await Promise.resolve();

      expect(mockBridge).not.toHaveBeenCalled();

      signalWorkerReady();
      await Promise.all([initialization, control]);
      expect(mockBridge).toHaveBeenCalledWith(
        expect.objectContaining({
          appId: "app-1",
          sessionGeneration: 1,
        }),
      );
    });

    it("starts the first app, skips duplicates, and replaces changed source", async () => {
      mockSingleApp();

      await bridge.initializeApps();
      await bridge.initializeApps();
      await sendSlider();

      expect(mockStartSessionRequest).toHaveBeenCalledOnce();
      expect(mockStartSessionRequest).toHaveBeenCalledWith({
        appId: "app-1",
        code: "generated app 1",
        sessionGeneration: 1,
      });
      expect(mockReplaceSessionRequest).not.toHaveBeenCalled();
      expect(mockBridge).toHaveBeenCalledWith(
        expect.objectContaining({
          appId: "app-1",
          sessionGeneration: 1,
        }),
      );
      const events: string[] = [];
      mockCreateMarimoFile.mockReturnValue("generated app 2");
      mockParseMarimoIslandApps.mockImplementation((_root, options) => {
        events.push(options?.materialize === false ? "inspect" : "materialize");
        return [app()];
      });
      mockStoreSet.mockImplementation((target, value) => {
        if (target === islandsPendingSessionsAtom && value instanceof Set) {
          events.push("reset");
        }
      });
      await bridge.initializeApps();

      expect(mockReplaceSessionRequest).toHaveBeenCalledOnce();
      expect(mockReplaceSessionRequest).toHaveBeenCalledWith({
        appId: "app-1",
        code: "generated app 2",
        sessionGeneration: 2,
      });
      expect(mockStoreSet).toHaveBeenCalledWith(
        islandsPendingSessionsAtom,
        new Set([2]),
      );
      expect(events).toEqual(["inspect", "reset", "materialize"]);
    });

    it("stops the matching active app", async () => {
      mockSingleApp();
      await bridge.initializeApps();
      mockStoreSet.mockClear();

      await bridge.stopSession("other-app");
      await bridge.stopSession("app-1");

      expect(mockStopSessionRequest).toHaveBeenCalledOnce();
      expect(mockStopSessionRequest).toHaveBeenCalledWith({
        appId: "app-1",
        sessionGeneration: 1,
      });
      expect(mockStoreSet.mock.calls[0]).toEqual([
        islandsPendingSessionsAtom,
        null,
      ]);
      expect(mockStoreSet.mock.calls[1]?.[0]).toBe(resetEditorAtom);

      mockBridge.mockClear();
      const control = sendSlider();
      await Promise.resolve();
      expect(mockBridge).not.toHaveBeenCalled();

      mockSingleApp("generated app 2");
      await bridge.initializeApps();
      await control;

      expect(mockBridge).toHaveBeenCalledWith(
        expect.objectContaining({ sessionGeneration: 2 }),
      );
    });

    it("replaces the active session after stop fails", async () => {
      mockSingleApp();
      await bridge.initializeApps();
      mockStopSessionRequest.mockRejectedValueOnce(new Error("stop failed"));

      await expect(bridge.stopSession("app-1")).rejects.toThrow("stop failed");

      mockSingleApp("generated app 2", "app-2");

      await bridge.initializeApps();

      expect(mockStartSessionRequest).toHaveBeenCalledOnce();
      expect(mockReplaceSessionRequest).toHaveBeenCalledWith({
        appId: "app-2",
        code: "generated app 2",
        sessionGeneration: 2,
      });
    });

    it("keeps controls sent during stop scoped to the stopped app", async () => {
      mockSingleApp();
      await bridge.initializeApps();
      mockBridge.mockClear();
      let finishStop!: () => void;
      mockStopSessionRequest.mockReturnValueOnce(
        new Promise<void>((resolve) => {
          finishStop = resolve;
        }),
      );

      const stop = bridge.stopSession("app-1");
      await vi.waitFor(() =>
        expect(mockStopSessionRequest).toHaveBeenCalledOnce(),
      );
      const control = sendSlider();
      mockSingleApp("generated app 2", "app-2");
      const nextInitialization = bridge.initializeApps();

      finishStop();
      await Promise.all([stop, control, nextInitialization]);

      expect(mockBridge).toHaveBeenCalledWith(
        expect.objectContaining({
          appId: "app-1",
          sessionGeneration: 1,
        }),
      );
    });

    it("allows initialization to retry after replacement fails", async () => {
      mockSingleApp();
      await bridge.initializeApps();
      mockCreateMarimoFile.mockReturnValue("generated app 2");
      mockReplaceSessionRequest.mockRejectedValueOnce(
        new Error("replacement failed"),
      );

      await expect(bridge.initializeApps()).rejects.toThrow(
        "replacement failed",
      );
      await bridge.initializeApps();

      expect(mockStartSessionRequest).toHaveBeenCalledOnce();
      expect(mockReplaceSessionRequest).toHaveBeenCalledTimes(2);
      expect(mockReplaceSessionRequest).toHaveBeenLastCalledWith({
        appId: "app-1",
        code: "generated app 2",
        sessionGeneration: 3,
      });
    });

    it("scopes controls to the replacement active when they were sent", async () => {
      mockSingleApp();
      await bridge.initializeApps();
      mockBridge.mockClear();
      mockCreateMarimoFile.mockReturnValue("generated app 2");
      let finishSecondApp!: () => void;
      let finishThirdApp!: () => void;
      mockReplaceSessionRequest
        .mockReturnValueOnce(
          new Promise<void>((resolve) => {
            finishSecondApp = resolve;
          }),
        )
        .mockReturnValueOnce(
          new Promise<void>((resolve) => {
            finishThirdApp = resolve;
          }),
        );

      const secondInitialization = bridge.initializeApps();
      await vi.waitFor(() =>
        expect(mockReplaceSessionRequest).toHaveBeenCalledOnce(),
      );
      const control = sendSlider();
      mockSingleApp("generated app 3", "app-2");
      const thirdInitialization = bridge.initializeApps();

      expect(mockBridge).not.toHaveBeenCalled();

      finishSecondApp();
      await vi.waitFor(() => expect(mockBridge).toHaveBeenCalledOnce());
      expect(mockBridge).toHaveBeenCalledWith(
        expect.objectContaining({
          appId: "app-1",
          sessionGeneration: 2,
        }),
      );

      finishThirdApp();
      await Promise.all([secondInitialization, thirdInitialization, control]);
    });

    it("keeps controls from a failed replacement out of the next app", async () => {
      mockSingleApp();
      await bridge.initializeApps();
      mockBridge.mockClear();
      mockCreateMarimoFile.mockReturnValue("generated app 2");
      let failReplacement!: (error: Error) => void;
      mockReplaceSessionRequest.mockReturnValueOnce(
        new Promise<void>((_resolve, reject) => {
          failReplacement = reject;
        }),
      );

      const failedInitialization = bridge.initializeApps();
      await vi.waitFor(() =>
        expect(mockReplaceSessionRequest).toHaveBeenCalledOnce(),
      );
      const control = sendSlider();
      failReplacement(new Error("replacement failed"));
      await expect(failedInitialization).rejects.toThrow("replacement failed");

      mockSingleApp("generated app 3", "app-2");
      await Promise.all([bridge.initializeApps(), control]);

      expect(mockBridge).toHaveBeenCalledWith(
        expect.objectContaining({
          appId: "app-1",
          sessionGeneration: 2,
        }),
      );
    });
  });

  describe("sendComponentValues", () => {
    beforeEach(initializeSingleApp);

    it("should include type field and token in control request", async () => {
      const request = {
        objectIds: [uiElementId("Hbol-0")],
        values: [58],
      };

      await bridge.sendComponentValues(request);

      expect(mockBridge).toHaveBeenCalledWith({
        appId: "app-1",
        functionName: "put_control_request",
        payload: {
          type: "update-ui-element",
          objectIds: ["Hbol-0"],
          values: [58],
          token: "test-uuid-12345",
        },
        sessionGeneration: 1,
      });
    });

    it("should preserve all request properties", async () => {
      const request = {
        objectIds: [uiElementId("slider-1"), uiElementId("slider-2")],
        values: [10, 20],
      };

      await bridge.sendComponentValues(request);

      expect(mockBridge).toHaveBeenCalledWith({
        appId: "app-1",
        functionName: "put_control_request",
        payload: expect.objectContaining({
          type: "update-ui-element",
          objectIds: ["slider-1", "slider-2"],
          values: [10, 20],
        }),
        sessionGeneration: 1,
      });
    });
  });

  describe("sendFunctionRequest", () => {
    beforeEach(initializeSingleApp);

    it("should include type field in control request", async () => {
      const request = {
        functionCallId: requestId("call-123"),
        namespace: "test_namespace",
        functionName: "my_function",
        args: { x: 1, y: 2 },
      };

      await bridge.sendFunctionRequest(request);

      expect(mockBridge).toHaveBeenCalledWith({
        appId: "app-1",
        functionName: "put_control_request",
        payload: {
          type: "invoke-function",
          functionCallId: "call-123",
          namespace: "test_namespace",
          functionName: "my_function",
          args: { x: 1, y: 2 },
        },
        sessionGeneration: 1,
      });
    });
  });

  describe("notebookBackend.notebook", () => {
    beforeEach(initializeSingleApp);

    it("sends notebook commands to the managed session's host", async () => {
      mockNotebookCall.mockResolvedValue({
        status: 202,
        body: {
          id: "run-1",
          notebook_id: "n1",
          runtime_id: "r1",
          origin: { kind: "cells", cell_ids: ["c1"] },
          created_at: "2026-10-01T09:20:00Z",
          state: { status: "queued" },
        },
      });

      const result = await bridge.notebookBackend
        .notebook("n1")
        .run({ cells: [{ id: "c1" }], idempotencyKey: "key-1" });

      expect(result.ok).toBe(true);
      expect(mockNotebookCall).toHaveBeenCalledWith({
        appId: "app-1",
        sessionGeneration: 1,
        call: expect.objectContaining({
          operation: "runtime.run",
          params: { notebook_id: "n1" },
          headers: { "idempotency-key": "key-1" },
          body: { cells: [{ id: "c1" }] },
        }),
      });
    });

    it("has no commands without an active session", async () => {
      await bridge.stopSession();

      expect(() => bridge.notebookBackend.notebook("n1")).toThrow(
        "No island session is active",
      );
    });
  });

  describe("sendModelValue", () => {
    beforeEach(initializeSingleApp);

    it("should include type field in control request", async () => {
      const request = {
        modelId: widgetModelId("widget-1"),
        message: {
          method: "update" as const,
          state: { value: 42 },
          bufferPaths: [],
        },
        buffers: [] as Base64String[],
      };

      await bridge.sendModelValue(request);

      expect(mockBridge).toHaveBeenCalledWith({
        appId: "app-1",
        functionName: "put_control_request",
        payload: {
          type: "model",
          modelId: "widget-1",
          message: {
            method: "update",
            state: { value: 42 },
            bufferPaths: [],
          },
          buffers: [],
        },
        sessionGeneration: 1,
      });
    });
  });

  describe("control request message format", () => {
    beforeEach(initializeSingleApp);

    it("should always include the type field required by msgspec", async () => {
      // Test all methods to ensure they include the type field
      await bridge.sendComponentValues({ objectIds: [], values: [] });
      await bridge.sendFunctionRequest({
        functionCallId: requestId(""),
        namespace: "",
        functionName: "",
        args: {},
      });
      await bridge.sendModelValue({
        modelId: widgetModelId(""),
        message: { method: "update", state: {}, bufferPaths: [] },
        buffers: [] as Base64String[],
      });

      // All calls should have the type field
      const allCalls = mockBridge.mock.calls;
      for (const call of allCalls) {
        const payload = call[0].payload;
        expect(payload).toHaveProperty("type");
        expect(typeof payload.type).toBe("string");
      }
    });
  });
});
