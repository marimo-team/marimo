/* Copyright 2026 Marimo. All rights reserved. */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Deferred } from "@/utils/Deferred";
import { atom } from "jotai";

const {
  mockBridge,
  mockNotebookReadFile,
  mockReadNotebook,
  mockWriteNotebook,
  mockNotebookCall,
  mockSetNotebookLayout,
  parentRequests,
  mockBootstrap,
  rpcListeners,
  mockNotebookSubscribe,
  mockNotebookUnsubscribe,
  workerState,
} = vi.hoisted(() => ({
  mockBridge: vi.fn(),
  mockNotebookReadFile: vi.fn(),
  mockReadNotebook: vi.fn(),
  mockWriteNotebook: vi.fn(),
  mockNotebookCall: vi.fn(),
  mockSetNotebookLayout: vi.fn(),
  parentRequests: {} as {
    persistNotebook?: (snapshot: {
      filename: string;
      contents: string;
    }) => Promise<void>;
  },
  mockBootstrap: vi.fn(),
  rpcListeners: {} as Record<
    string,
    (message?: { id: string; event: string }) => void
  >,
  mockNotebookSubscribe: vi.fn(),
  mockNotebookUnsubscribe: vi.fn(),
  workerState: { interruptBuffer: undefined as Uint8Array | undefined },
}));

// Mock browser globals before any imports
vi.stubGlobal("crossOriginIsolated", true);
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

class MockURL extends URL {
  public static override createObjectURL = vi.fn(() => "blob:mock-url");
  public static override revokeObjectURL = vi.fn();
}
vi.stubGlobal("URL", MockURL);

vi.mock("@/core/wasm/rpc", () => ({
  getWorkerRPC: (_worker: Worker, handlers?: typeof parentRequests) => {
    Object.assign(parentRequests, handlers);
    return {
      send: { bootstrap: mockBootstrap },
      proxy: {
        request: {
          bridge: mockBridge,
          startSession: vi.fn(),
          readFile: vi.fn(),
          readNotebook: mockReadNotebook,
          writeNotebook: mockWriteNotebook,
          notebookSubscribe: mockNotebookSubscribe,
          notebookUnsubscribe: mockNotebookUnsubscribe,
          notebookCall: mockNotebookCall,
          setNotebookLayout: mockSetNotebookLayout,
          setInterruptBuffer: (buffer: Uint8Array) => {
            workerState.interruptBuffer = buffer;
          },
        },
      },
      addMessageListener: (
        event: string,
        cb: (typeof rpcListeners)[string],
      ) => {
        rpcListeners[event] = cb;
      },
    };
  },
}));

vi.mock("@/core/meta/globals", () => ({
  getMarimoVersion: () => "0.0.0-test",
}));

vi.mock("@/core/wasm/utils", () => ({
  isWasm: () => true,
}));

vi.mock("@/core/wasm/store", () => ({
  fallbackFileStore: { readFile: vi.fn(), saveFile: vi.fn() },
  notebookFileStore: { readFile: mockNotebookReadFile, saveFile: vi.fn() },
}));

// Import after all mocks are set up
import { store } from "@/core/state/jotai";
import { initialModeAtom } from "@/core/mode";
import {
  createNotebookReplica,
  createReplicaFrame,
  type NotebookReplica,
} from "@/core/notebook/replica";
import {
  configurationRecord,
  seedConfiguration,
} from "@/__mocks__/configuration";
import { MockExecutions } from "@/__mocks__/executions";
import { mockAnimationFrames } from "@/__mocks__/animation-frames";
import { fixtureMessages } from "@/core/notebook/replica/__tests__/fixtures";
import { notebookIsRunningAtom } from "@/core/executions";
import { partial } from "@/__mocks__/partial";
import type { DocumentModel } from "@/core/notebook/document";
import {
  activeDocumentModelAtom,
  activeNotebookReplicaAtom,
} from "@/core/session/active-notebook";
import * as document from "@/core/cells/document";
import { fallbackFileStore, notebookFileStore } from "../store";
import { reloadSafe } from "@/utils/reload-safe";
vi.mock("@/utils/reload-safe", () => ({ reloadSafe: vi.fn() }));
import { getWasmWorkerName, PyodideBridge } from "../bridge";

beforeEach(() => {
  Reflect.deleteProperty(window, "_marimo_private_PyodideBridge");
  void PyodideBridge.INSTANCE;
});

describe("PyodideBridge.readCode", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    store.set(initialModeAtom, undefined);
  });

  it("reads from notebookFileStore in read mode", async () => {
    store.set(initialModeAtom, "read");
    // Trigger getSaveWorker — it reads the current mode and returns a stub
    // whose readNotebook delegates to notebookFileStore.
    rpcListeners.initialized();
    mockNotebookReadFile.mockResolvedValue(
      "import numpy as np\nprint(np.__version__)",
    );

    const result = await PyodideBridge.INSTANCE.readCode();

    expect(result).toEqual({
      contents: "import numpy as np\nprint(np.__version__)",
    });
    expect(mockNotebookReadFile).toHaveBeenCalledTimes(1);
  });

  it("returns empty string when notebookFileStore has no code in read mode", async () => {
    store.set(initialModeAtom, "read");
    rpcListeners.initialized();
    mockNotebookReadFile.mockResolvedValue(null);

    const result = await PyodideBridge.INSTANCE.readCode();

    expect(result).toEqual({ contents: "" });
  });

  it("reads current source after pending edits reach the host in edit mode", async () => {
    store.set(initialModeAtom, "edit");
    const flushed = new Deferred<void>();
    vi.spyOn(document, "flushDocument").mockReturnValue(flushed.promise);
    const source = {
      contents: "# current unsaved notebook",
      source: { notebookId: "n1", etag: "v2" },
    };
    mockBridge.mockResolvedValue(source);
    mockReadNotebook.mockResolvedValue("");

    const reading = PyodideBridge.INSTANCE.readCode();

    expect(document.flushDocument).toHaveBeenCalledOnce();
    expect(mockBridge).not.toHaveBeenCalled();
    flushed.resolve();

    expect(await reading).toEqual(source);
    expect(mockBridge).toHaveBeenCalledWith({
      functionName: "read_code",
      payload: undefined,
    });
    expect(mockReadNotebook).not.toHaveBeenCalled();
    expect(mockWriteNotebook).not.toHaveBeenCalled();
    expect(mockNotebookReadFile).not.toHaveBeenCalled();
  });
});

describe("PyodideBridge.sendFileDetails", () => {
  const pending = atom(false);
  const flush = vi.fn<DocumentModel["flush"]>();
  const request = { path: "/marimo/./notebook.py", maxBytes: 1024 };
  const details = {
    contents: "# current unsaved notebook",
    source: { notebookId: "n1", etag: "v2" },
  };

  beforeEach(() => {
    vi.clearAllMocks();
    store.set(pending, true);
    store.set(
      activeDocumentModelAtom,
      partial<DocumentModel>({ hasPendingEditsAtom: pending, flush }),
    );
  });

  afterEach(() => {
    store.set(activeDocumentModelAtom, null);
    flush.mockReset();
  });

  it("reads a synchronized notebook once without flushing", async () => {
    store.set(pending, false);
    mockBridge.mockResolvedValue(details);
    expect(await PyodideBridge.INSTANCE.sendFileDetails(request)).toEqual(
      details,
    );
    expect(mockBridge).toHaveBeenCalledExactlyOnceWith({
      functionName: "file_details",
      payload: request,
    });
    expect(flush).not.toHaveBeenCalled();
  });

  it("waits for pending edits before making a single file-details request", async () => {
    type Revision = Awaited<ReturnType<DocumentModel["flush"]>>;
    const flushed = new Deferred<Revision>();
    flush.mockReturnValue(flushed.promise);
    mockBridge.mockResolvedValue(details);

    const reading = PyodideBridge.INSTANCE.sendFileDetails(request);
    expect(flush).toHaveBeenCalledOnce();
    expect(mockBridge).not.toHaveBeenCalled();
    flushed.resolve(partial<Revision>({ notebook_id: "n1", etag: "v2" }));
    expect(await reading).toEqual(details);
    expect(mockBridge).toHaveBeenCalledExactlyOnceWith({
      functionName: "file_details",
      payload: request,
    });
    expect(mockWriteNotebook).not.toHaveBeenCalled();
    expect(notebookFileStore.saveFile).not.toHaveBeenCalled();
    expect(fallbackFileStore.saveFile).not.toHaveBeenCalled();
  });

  it("propagates the original sync error for the active notebook", async () => {
    const error = new Error("Edit rejected");
    flush.mockRejectedValue(error);
    mockBridge.mockResolvedValue("needs_sync");
    await expect(PyodideBridge.INSTANCE.sendFileDetails(request)).rejects.toBe(
      error,
    );
    expect(mockBridge).toHaveBeenCalledExactlyOnceWith({
      functionName: "file_details",
      payload: { ...request, syncFailed: true },
    });
  });

  it("downloads an unrelated file after a failed sync", async () => {
    flush.mockRejectedValue(new Error("Document sync failed"));
    const response = { contents: "a,b", source: null };
    mockBridge.mockResolvedValue(response);
    const path = "/marimo/data.csv";
    expect(await PyodideBridge.INSTANCE.sendFileDetails({ path })).toEqual(
      response,
    );
    expect(flush).toHaveBeenCalledOnce();
    expect(mockBridge).toHaveBeenCalledExactlyOnceWith({
      functionName: "file_details",
      payload: { path, syncFailed: true },
    });
  });
});

it("restarts using the save worker even if the execution worker is unresponsive", async () => {
  vi.clearAllMocks();
  store.set(initialModeAtom, "edit");
  rpcListeners.initialized();
  const blocked = new Deferred<never>();
  mockBridge.mockReturnValue(blocked.promise);
  const flush = vi
    .spyOn(document, "flushDocument")
    .mockReturnValue(blocked.promise);
  mockReadNotebook.mockResolvedValue("# recovered source");
  try {
    await PyodideBridge.INSTANCE.sendRestart();
    expect(mockReadNotebook).toHaveBeenCalledOnce();
    expect(notebookFileStore.saveFile).toHaveBeenCalledWith(
      "# recovered source",
    );
    expect(fallbackFileStore.saveFile).toHaveBeenCalledWith(
      "# recovered source",
    );
    expect(reloadSafe).toHaveBeenCalledOnce();
    expect(mockBridge).not.toHaveBeenCalled();
    expect(flush).not.toHaveBeenCalled();
  } finally {
    flush.mockRestore();
    store.set(initialModeAtom, undefined);
  }
});

describe("PyodideBridge.exportAsScript", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("returns the script export from the Python bridge", async () => {
    const exportedFile = {
      contents: '# %%\nprint("hello")',
      filename: "notebook.script.py",
      mediaType: "text/plain; charset=utf-8",
    };
    mockBridge.mockResolvedValue(exportedFile);

    const result = await PyodideBridge.INSTANCE.exportAsScript({
      download: false,
    });

    expect(mockBridge).toHaveBeenCalledWith({
      functionName: "export_script",
      payload: { download: false },
    });
    expect(result).toEqual(exportedFile);
  });
});

describe("PyodideBridge notebook persistence", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    store.set(initialModeAtom, "edit");
    rpcListeners.initialized();
    mockWriteNotebook.mockResolvedValue(undefined);
  });

  afterEach(() => {
    store.set(initialModeAtom, undefined);
  });

  it("persists exactly the host's content before acknowledging storage", async () => {
    const durable = new Deferred<void>();
    const snapshot = { filename: "notebook.py", contents: "# host revision" };
    mockWriteNotebook.mockReturnValueOnce(durable.promise);
    const writing = parentRequests.persistNotebook!(snapshot);
    await Promise.resolve();
    expect(mockWriteNotebook).toHaveBeenCalledWith(snapshot);
    expect(notebookFileStore.saveFile).not.toHaveBeenCalled();
    durable.resolve();
    await writing;
    expect(notebookFileStore.saveFile).toHaveBeenCalledWith(snapshot.contents);
    expect(fallbackFileStore.saveFile).toHaveBeenCalledWith(snapshot.contents);
  });

  it("propagates storage failure without updating the URL", async () => {
    mockWriteNotebook.mockRejectedValueOnce(new Error("IndexedDB failed"));
    await expect(
      parentRequests.persistNotebook!({
        filename: "notebook.py",
        contents: "# host",
      }),
    ).rejects.toThrow("IndexedDB failed");
    expect(notebookFileStore.saveFile).not.toHaveBeenCalled();
  });
});

it("cancels a pending notebook subscription before its RPC response", async () => {
  vi.clearAllMocks();
  store.set(initialModeAtom, "read");
  rpcListeners.initialized();
  const pending = new Deferred<void>();
  mockNotebookSubscribe.mockReturnValue(pending.promise);
  mockNotebookUnsubscribe.mockResolvedValue(undefined);
  const controller = new AbortController();
  try {
    const backend = await PyodideBridge.INSTANCE.createNotebookBackend();
    const following = backend.transport(
      { cursor: null, signal: controller.signal },
      { open: vi.fn(), message: vi.fn() },
    );
    await vi.waitFor(() =>
      expect(mockNotebookSubscribe).toHaveBeenCalledOnce(),
    );
    const [{ id }] = mockNotebookSubscribe.mock.calls[0];
    controller.abort();
    await following;
    expect(mockNotebookUnsubscribe.mock.calls).toEqual([[id]]);

    pending.resolve();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(mockNotebookUnsubscribe.mock.calls).toEqual([[id]]);
  } finally {
    controller.abort();
    pending.resolve();
    store.set(initialModeAtom, undefined);
  }
});

it("raises the interrupt buffer for a cancelled running run before the worker takes the call", async () => {
  vi.clearAllMocks();
  store.set(initialModeAtom, "read");
  rpcListeners.initialized();
  const run = {
    id: "run-1",
    notebook_id: "n1",
    runtime_id: "r1",
    origin: { kind: "code", code: "pass" },
    created_at: "2026-10-01T09:20:00Z",
    state: { status: "running", started_at: "2026-10-01T09:20:11Z" },
  };
  const replicaWith = (status: string) =>
    ({
      executionsAtom: atom({
        runs: new Map([["run-1", { ...run, state: { status } }]]),
        executions: new Map(),
        latest: new Map(),
      }),
    }) as unknown as NotebookReplica;
  const buffer = workerState.interruptBuffer!;
  buffer[0] = 0;
  mockNotebookCall.mockResolvedValue({ status: 202, body: run });
  mockNotebookCall.mockImplementationOnce(async () => {
    expect(buffer[0]).toBe(2);
    return { status: 202, body: run };
  });
  try {
    const backend = await PyodideBridge.INSTANCE.createNotebookBackend();
    const notebook = backend.notebook("n1");

    store.set(activeNotebookReplicaAtom, replicaWith("running"));
    expect((await notebook.cancel({ runId: "run-1" })).ok).toBe(true);
    expect(buffer[0]).toBe(2);
    expect(mockNotebookCall).toHaveBeenCalledOnce();

    buffer[0] = 0;
    store.set(activeNotebookReplicaAtom, replicaWith("queued"));
    expect((await notebook.cancel({ runId: "run-1" })).ok).toBe(true);
    expect(buffer[0]).toBe(0);
    expect(mockNotebookCall).toHaveBeenCalledTimes(2);
  } finally {
    buffer[0] = 0;
    store.set(activeNotebookReplicaAtom, null);
    store.set(initialModeAtom, undefined);
  }
});

it.each(["running", "completed", null])(
  "signals runtime work before the RPC with recorded run status %s",
  async (status) => {
    vi.clearAllMocks();
    store.set(initialModeAtom, "read");
    rpcListeners.initialized();
    const run = {
      id: "run-1",
      notebook_id: "n1",
      runtime_id: "r1",
      origin: { kind: "code", code: "pass" },
      created_at: "2026-10-01T09:20:00Z",
      state: { status: "running", started_at: "2026-10-01T09:20:11Z" },
    };
    const replicaWith = (status: string) =>
      ({
        executionsAtom: atom({
          runs: new Map([["run-1", { ...run, state: { status } }]]),
          executions: new Map(),
          latest: new Map(),
        }),
      }) as unknown as NotebookReplica;
    const buffer = workerState.interruptBuffer!;
    buffer[0] = 0;
    const accepted = {
      status: 202,
      body: {
        id: "r1",
        notebook_id: "n1",
        marimo_version: null,
        created_at: "2026-10-01T09:20:11Z",
        state: { status: "ready" },
      },
    };
    mockNotebookCall.mockImplementation(async () => {
      expect(buffer[0]).toBe(2);
      return accepted;
    });
    try {
      const backend = await PyodideBridge.INSTANCE.createNotebookBackend();
      const notebook = backend.notebook("n1");

      store.set(
        activeNotebookReplicaAtom,
        status === null ? null : replicaWith(status),
      );
      expect((await notebook.interrupt()).ok).toBe(true);
      expect(buffer[0]).toBe(2);

      // Nothing holds the worker, so it takes the call and ends queued runs.
      buffer[0] = 0;
      store.set(activeNotebookReplicaAtom, replicaWith("queued"));
      expect((await notebook.interrupt()).ok).toBe(true);
      expect(buffer[0]).toBe(2);
      expect(mockNotebookCall).toHaveBeenCalledTimes(2);
      buffer[0] = 0;

      // The worker took the queued run before the interrupt reached it.
      const deliver = (status: string) =>
        rpcListeners.notebookEvent({
          id: "sub",
          event: JSON.stringify({
            event: "run",
            data: { run: { ...run, state: { status } } },
          }),
        });
      deliver("running");
      expect(buffer[0]).toBe(2);
      buffer[0] = 0;
      deliver("completed");
      expect(buffer[0]).toBe(0);
    } finally {
      buffer[0] = 0;
      store.set(activeNotebookReplicaAtom, null);
      store.set(initialModeAtom, undefined);
    }
  },
);

it("raises the interrupt buffer once a run cancelled while queued starts", async () => {
  vi.clearAllMocks();
  store.set(initialModeAtom, "read");
  rpcListeners.initialized();
  const run = {
    id: "run-1",
    notebook_id: "n1",
    runtime_id: "r1",
    origin: { kind: "code", code: "pass" },
    created_at: "2026-10-01T09:20:00Z",
    state: { status: "queued" },
  };
  store.set(activeNotebookReplicaAtom, {
    executionsAtom: atom({
      runs: new Map([["run-1", run]]),
      executions: new Map(),
      latest: new Map(),
    }),
  } as unknown as NotebookReplica);
  const buffer = workerState.interruptBuffer!;
  buffer[0] = 0;
  mockNotebookCall.mockResolvedValue({ status: 202, body: run });
  const deliver = (status: string) =>
    rpcListeners.notebookEvent({
      id: "sub",
      event: JSON.stringify({
        event: "run",
        data: { run: { ...run, state: { status } } },
      }),
    });
  try {
    const backend = await PyodideBridge.INSTANCE.createNotebookBackend();
    const notebook = backend.notebook("n1");
    expect((await notebook.cancel({ runId: "run-1" })).ok).toBe(true);
    expect(buffer[0]).toBe(0);

    // The worker took the run before the cancellation reached it.
    deliver("running");
    expect(buffer[0]).toBe(2);
    buffer[0] = 0;
    deliver("running");
    deliver("completed");
    expect(buffer[0]).toBe(0);
  } finally {
    buffer[0] = 0;
    store.set(activeNotebookReplicaAtom, null);
    store.set(initialModeAtom, undefined);
  }
});

describe("getWasmWorkerName", () => {
  afterEach(() => {
    delete (window as unknown as { __MARIMO_HAS_WASM_CONTROLLER__?: boolean })
      .__MARIMO_HAS_WASM_CONTROLLER__;
  });

  it("returns the default worker name without suffix", () => {
    expect(getWasmWorkerName()).toBe("marimo");
  });

  it("appends ::controller when the host opts in", () => {
    (
      window as unknown as { __MARIMO_HAS_WASM_CONTROLLER__?: boolean }
    ).__MARIMO_HAS_WASM_CONTROLLER__ = true;
    expect(getWasmWorkerName()).toBe("marimo::controller");
  });

  it("does not append the suffix for non-true values", () => {
    (
      window as unknown as { __MARIMO_HAS_WASM_CONTROLLER__?: unknown }
    ).__MARIMO_HAS_WASM_CONTROLLER__ = "true";
    expect(getWasmWorkerName()).toBe("marimo");
  });
});

it("signals an interrupt once across pending, completed, and lost-reply retries", async () => {
  vi.clearAllMocks();
  store.set(initialModeAtom, "read");
  rpcListeners.initialized();
  const buffer = workerState.interruptBuffer!;
  buffer[0] = 0;
  const clock = vi.spyOn(performance, "now").mockReturnValue(0);
  const pending = new Deferred<unknown>();
  const accepted = {
    status: 202,
    body: {
      id: "r1",
      notebook_id: "n1",
      marimo_version: null,
      created_at: "2026-10-01T09:20:11Z",
      state: { status: "ready" },
    },
  };
  mockNotebookCall.mockImplementation(() => pending.promise);
  try {
    const backend = await PyodideBridge.INSTANCE.createNotebookBackend();
    const notebook = backend.notebook("n1");
    const options = { idempotencyKey: "retry-interrupt" };
    const first = notebook.interrupt(options);
    expect(buffer[0]).toBe(2);
    buffer[0] = 0;
    const retry = notebook.interrupt(options);
    expect(buffer[0]).toBe(0);
    pending.resolve(accepted);
    expect(await retry).toEqual(await first);
    await notebook.interrupt(options);
    expect(buffer[0]).toBe(0);
    expect(mockNotebookCall).toHaveBeenCalledTimes(3);

    mockNotebookCall.mockRejectedValueOnce(new Error("Lost reply"));
    await expect(
      notebook.interrupt({ idempotencyKey: "lost-interrupt" }),
    ).rejects.toThrow("Lost reply");
    expect(buffer[0]).toBe(2);
    buffer[0] = 0;
    await notebook.interrupt({ idempotencyKey: "lost-interrupt" });
    expect(buffer[0]).toBe(0);

    // A new user action still signals; settled receipts expire with the worker's.
    await notebook.interrupt();
    expect(buffer[0]).toBe(2);
    buffer[0] = 0;
    clock.mockReturnValue(300_001);
    await notebook.interrupt(options);
    expect(buffer[0]).toBe(2);
  } finally {
    buffer[0] = 0;
    clock.mockRestore();
    store.set(initialModeAtom, undefined);
  }
});

it("cancels a received running event before the display frame catches up", async () => {
  vi.clearAllMocks();
  const advanceFrame = mockAnimationFrames();
  store.set(initialModeAtom, "read");
  rpcListeners.initialized();
  mockNotebookSubscribe.mockResolvedValue(undefined);
  mockNotebookUnsubscribe.mockResolvedValue(undefined);
  const backend = await PyodideBridge.INSTANCE.createNotebookBackend();
  const replica = createNotebookReplica(store);
  store.set(activeNotebookReplicaAtom, replica);
  const lifetime = new AbortController();
  const frame = createReplicaFrame(store, replica, { signal: lifetime.signal });
  const disconnect = replica.connect(backend, { onNotification: vi.fn() });
  const buffer = workerState.interruptBuffer!;
  buffer[0] = 0;
  try {
    await vi.waitFor(() =>
      expect(mockNotebookSubscribe).toHaveBeenCalledOnce(),
    );
    const [{ id }] = mockNotebookSubscribe.mock.calls[0];
    const receive = (event: unknown) =>
      rpcListeners.notebookEvent({ id, event: JSON.stringify(event) });
    fixtureMessages("notebook-events.sse").forEach(receive);
    advanceFrame();
    const before = store.get(frame.executionsAtom);
    const run = {
      id: "run-cancel-before-frame",
      notebook_id: "n1",
      runtime_id: "r1",
      origin: { kind: "code", code: "pass" },
      created_at: "2026-10-01T09:20:00Z",
      state: { status: "running", started_at: "2026-10-01T09:20:11Z" },
    };
    receive({ event: "run", id: "1000", data: { run } });
    receive({
      event: "execution",
      id: "1001",
      data: { execution: { ...MockExecutions.running("c1"), run_id: run.id } },
    });
    expect(store.get(notebookIsRunningAtom)).toBe(true);
    expect(store.get(frame.executionsAtom)).toBe(before);
    expect(buffer[0]).toBe(0);
    mockNotebookCall.mockImplementationOnce(async () => {
      expect(buffer[0]).toBe(2);
      return { status: 202, body: run };
    });
    expect((await backend.notebook("n1").cancel({ runId: run.id })).ok).toBe(
      true,
    );
    expect(buffer[0]).toBe(2);
    expect(store.get(frame.executionsAtom)).toBe(before);
    advanceFrame();
    expect(store.get(frame.executionsAtom)).toBe(
      store.get(replica.executionsAtom),
    );
  } finally {
    lifetime.abort();
    disconnect();
    buffer[0] = 0;
    store.set(activeNotebookReplicaAtom, null);
    store.set(initialModeAtom, undefined);
  }
});

it("saves configuration through the WASM notebook command instead of the legacy RPC", async () => {
  vi.clearAllMocks();
  store.set(initialModeAtom, "edit");
  rpcListeners.initialized();
  const replica = seedConfiguration(store);
  try {
    const backend = await PyodideBridge.INSTANCE.createNotebookBackend();
    store.set(replica.backendAtom, backend);
    mockNotebookCall.mockResolvedValue({
      status: 200,
      body: configurationRecord(),
    });
    await PyodideBridge.INSTANCE.saveUserConfig([
      { path: ["display", "theme"], value: "dark" },
    ]);
    expect(mockNotebookCall).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({
        operation: "notebook.extensions.configuration.set",
        body: {
          source_id: "user",
          changes: [{ path: ["display", "theme"], value: "dark" }],
        },
      }),
    );
    expect(mockBridge).not.toHaveBeenCalled();
    expect(store.get(replica.configurationAtom)).toEqual(configurationRecord());
  } finally {
    store.set(activeNotebookReplicaAtom, null);
    store.set(initialModeAtom, undefined);
  }
});
