/* Copyright 2026 Marimo. All rights reserved. */
// @vitest-environment jsdom

import { runId } from "@/__tests__/branded";
import { type NotebookTransport, StreamStopped } from "@marimo-team/client";
import { createStore } from "jotai";
import { afterEach, describe, expect, it, onTestFinished, vi } from "vitest";
import { Deferred } from "@/utils/Deferred";
import { ConnectionState } from "../../../session/types";
import type { ConnectionStatus } from "../connection";
import { createNotebookReplica } from "../replica";
import { fakeBackend, fixtureEvents, fixtureMessages } from "./fixtures";

/** One connection the fake transport opened. */
interface Attempt {
  readonly cursor: string | null;
  readonly signal: AbortSignal;
  open(): void;
  receive(message: unknown): void;
  /** End the connection so the stream reconnects. */
  drop(): void;
  /** End the stream, with the status the editor shows if the transport has one. */
  stop(status?: ConnectionStatus): void;
}

function setup({ batched = false } = {}) {
  const attempts: Attempt[] = [];
  const transport: NotebookTransport = ({ cursor, signal }, handlers) =>
    new Promise((resolve, reject) => {
      attempts.push({
        cursor,
        signal,
        open: handlers.open,
        receive: (message) => {
          handlers.message(message);
          if (!batched) {
            client.flush();
          }
        },
        drop: resolve,
        stop: (status) =>
          reject(new StreamStopped("stopped", { cause: status })),
      });
      signal.addEventListener("abort", () => resolve(), { once: true });
    });
  const onNotification = vi.fn();
  const checkHealth = vi.fn(async () => true);
  const store = createStore();
  const backend = fakeBackend({ transport, checkHealth });
  const client = createNotebookReplica(store);
  /** Follow the backend until `signal` aborts. */
  const connect = (signal: AbortSignal) => {
    const disconnect = client.connect(backend, {
      onNotification: (notification) => onNotification({ data: notification }),
    });
    signal.addEventListener("abort", disconnect, { once: true });
  };
  let next = 0;
  /** Wait for the next connection, and open it. */
  const opened = async () => {
    await vi.waitFor(() => expect(attempts.length).toBeGreaterThan(next));
    const attempt = attempts[next++];
    attempt.open();
    return attempt;
  };
  return {
    attempts,
    backend,
    client,
    connect,
    onNotification,
    store,
    checkHealth,
    opened,
  };
}

const lifetimes: AbortController[] = [];
function lifetime() {
  const controller = new AbortController();
  lifetimes.push(controller);
  return controller;
}

afterEach(() => {
  lifetimes.splice(0).forEach((controller) => controller.abort());
  vi.useRealTimers();
});

/** Wait out the stream's backoff before it reconnects. */
const backoff = () => vi.advanceTimersByTimeAsync(2000);

const kernelReady = {
  event: "marimo",
  data: { marimo: { op: "kernel-ready", resumed: false } },
};

const notebook = {
  id: "nb/with space",
  project_id: "p1",
  path: null,
  name: "Notebook",
  operations: ["notebook.edit"],
  modified_at: null,
};

describe("NotebookReplica lifetime", () => {
  it("ends the previous connection when it connects again", async () => {
    const { attempts, backend, client, opened, store } = setup();
    const first = client.connect(backend, { onNotification: vi.fn() });
    const { receive } = await opened();
    fixtureMessages("notebook-events.sse").forEach(receive);
    const second = client.connect(backend, { onNotification: vi.fn() });
    onTestFinished(second);
    expect(attempts[0].signal.aborted).toBe(true);
    expect(store.get(client.documentAtom)).toBeNull();
    await opened();
    first();
    expect(attempts[1].signal.aborted).toBe(false);
    expect(store.get(client.connectionAtom)).toEqual({
      state: ConnectionState.OPEN,
    });
  });

  it("exposes the backend it follows until that connection ends", async () => {
    const { backend, client, opened, store } = setup();
    expect(store.get(client.backendAtom)).toBeNull();
    const disconnect = client.connect(backend, { onNotification: vi.fn() });
    expect(store.get(client.backendAtom)).toBe(backend);
    const { receive, drop } = await opened();
    fixtureMessages("notebook-events.sse").forEach(receive);
    receive({ event: "reset", data: {} });
    drop();
    expect(store.get(client.backendAtom)).toBe(backend);

    const other = fakeBackend();
    onTestFinished(client.connect(other, { onNotification: vi.fn() }));
    expect(store.get(client.backendAtom)).toBe(other);
    disconnect();
    expect(store.get(client.backendAtom)).toBe(other);
  });

  it("exposes identity and capabilities only after the notebook is ready", async () => {
    const { connect, opened, client, store } = setup();
    connect(lifetime().signal);
    const { receive } = await opened();
    receive({ event: "notebook", data: { notebook } });
    expect(store.get(client.notebookAtom)).toBeNull();
    receive({ event: "ready", id: "1", data: {} });
    expect(store.get(client.notebookAtom)).toEqual(notebook);
    receive({
      event: "notebook",
      id: "2",
      data: { notebook: { ...notebook, operations: [] } },
    });
    expect(store.get(client.notebookAtom)?.operations).toEqual([]);
    receive({ event: "notebook.removed", id: "3", data: { id: notebook.id } });
    expect(store.get(client.notebookAtom)).toBeNull();
  });

  it.each(["r1", "new-runtime", null])(
    "restores completed scratch output only for its runtime (snapshot runtime %s)",
    async (runtimeId) => {
      const { connect, opened, client, store } = setup();
      connect(lifetime().signal);
      const { receive } = await opened();
      const events = fixtureEvents("notebook-events.sse");
      events.forEach(receive);
      const previous = store.get(client.executionsAtom).scratchConsole;
      expect(previous?.items.get("o3")).toMatchObject({
        content: { kind: "text", text: "2\n" },
      });

      receive({ event: "reset", data: {} });
      for (const event of events) {
        if (event.event === "notebook" || event.event === "ready") {
          receive(event);
        } else if (event.event === "runtime" && runtimeId !== null) {
          receive({
            ...event,
            data: { runtime: { ...event.data.runtime, id: runtimeId } },
          });
        }
      }
      expect(store.get(client.executionsAtom).scratchConsole).toBe(
        runtimeId === "r1" ? previous : undefined,
      );
    },
  );

  it("rebuilds the replica after a reconnect reset selects a new notebook", async () => {
    vi.useFakeTimers();
    const { connect, opened, client, store } = setup();
    connect(lifetime().signal);
    const first = await opened();
    fixtureMessages("notebook-events.sse").forEach(first.receive);
    expect(store.get(client.documentAtom)?.revision.notebook_id).toBe("n1");

    first.drop();
    await backoff();
    expect(store.get(client.documentAtom)?.revision.notebook_id).toBe("n1");
    expect(store.get(client.notebookAtom)).toBeNull();
    const second = await opened();
    expect(second.cursor).toBe("98");
    second.receive({ event: "reset", data: {} });
    // What was on show stays until the snapshot that replaces it is ready.
    const replacement = fixtureMessages("notebook-events.sse").map((event) =>
      JSON.parse(JSON.stringify(event).replaceAll('"n1"', '"n2"')),
    );
    const ready = fixtureEvents("notebook-events.sse").findIndex(
      (event) => event.event === "ready",
    );
    replacement.slice(0, ready).forEach(second.receive);
    expect(store.get(client.documentAtom)).toBeNull();
    expect(store.get(client.shownDocumentAtom)?.revision.notebook_id).toBe(
      "n1",
    );
    replacement.slice(ready).forEach(second.receive);
    expect(store.get(client.documentAtom)?.revision.notebook_id).toBe("n2");
    expect(store.get(client.shownDocumentAtom)).toBe(
      store.get(client.documentAtom),
    );
    expect(store.get(client.connectionAtom).state).toBe(ConnectionState.OPEN);
    expect(store.get(client.notebookAtom)?.id).toBe("n2");
  });

  it("preserves output revisions across an unchanged replacement snapshot", async () => {
    const { connect, opened, client, store } = setup();
    connect(lifetime().signal);
    const { receive } = await opened();
    const snapshot = fixtureMessages("notebook-events.sse");
    snapshot.forEach(receive);
    const before = store.get(client.executionsAtom);
    expect(
      [...before.executions.values()].some(
        (execution) => execution.outputVersion > 0,
      ),
    ).toBe(true);

    receive({ event: "reset", data: {} });
    snapshot.filter((event) => event.event !== "ready").forEach(receive);
    receive({ event: "ready", id: "98", data: {} });
    expect(store.get(client.executionsAtom)).toEqual(before);
  });

  it("keeps what is on show when the snapshot replacing it is interrupted", async () => {
    vi.useFakeTimers();
    const { connect, opened, client, store } = setup();
    connect(lifetime().signal);
    const first = await opened();
    fixtureMessages("notebook-events.sse").forEach(first.receive);
    const replacement = fixtureMessages("notebook-events.sse").map((event) =>
      JSON.parse(JSON.stringify(event).replaceAll('"n1"', '"n2"')),
    );

    first.receive({ event: "reset", data: {} });
    replacement.slice(0, 3).forEach(first.receive);
    first.drop();
    await backoff();
    expect(store.get(client.documentAtom)).toBeNull();
    expect(store.get(client.shownDocumentAtom)?.revision.notebook_id).toBe(
      "n1",
    );

    // The partial snapshot cannot be resumed, so the stream starts over.
    const second = await opened();
    expect(second.cursor).toBeNull();
    second.receive({ event: "reset", data: {} });
    replacement.forEach(second.receive);
    expect(store.get(client.documentAtom)?.revision.notebook_id).toBe("n2");
    expect(store.get(client.notebookAtom)?.id).toBe("n2");
  });

  it.each([
    ["a message that is not an event", "{broken"],
    ["an event from another notebook", "identity"],
  ])("stops consuming a stream on %s", async (_name, message) => {
    const { connect, opened, client, store, onNotification } = setup();
    connect(lifetime().signal);
    const attempt = await opened();
    if (message === "identity") {
      attempt.receive({ event: "notebook", data: { notebook } });
      attempt.receive({
        event: "notebook",
        data: { notebook: { ...notebook, id: "n2" } },
      });
    } else {
      attempt.receive(message);
    }
    attempt.receive({
      event: "marimo",
      data: { marimo: { op: "reload" } },
    });
    await vi.waitFor(() =>
      expect(store.get(client.connectionAtom).state).toBe(
        ConnectionState.CLOSED,
      ),
    );
    expect(store.get(client.connectionAtom)).toMatchInlineSnapshot(`
      {
        "code": "KERNEL_DISCONNECTED",
        "reason": "Failed to decode notebook message",
        "state": "CLOSED",
      }
    `);
    expect(attempt.signal.aborted).toBe(true);
    expect(onNotification).not.toHaveBeenCalled();
  });

  it("exposes the confirmed document until the lifetime ends", async () => {
    vi.useFakeTimers();
    const { connect, opened, client, store } = setup();
    const current = lifetime();
    connect(current.signal);
    const attempt = await opened();
    const snapshot = fixtureMessages("notebook-events.sse");
    snapshot.slice(0, -4).forEach(attempt.receive);
    expect(store.get(client.documentAtom)).toBeNull();
    expect(store.get(client.runtimeAtom)).toBeNull();
    snapshot.slice(-4).forEach(attempt.receive);
    expect(store.get(client.documentAtom)?.revision.order).toEqual([
      "c1",
      "c3",
      "k7f2",
    ]);
    expect(store.get(client.runtimeAtom)?.id).toBe("r1");
    expect(
      store.get(client.executionsAtom).runs.has(runId("run-scratch")),
    ).toBe(true);
    expect(store.get(client.resultsAtom).size).toBe(3);
    attempt.drop();
    await backoff();
    expect(store.get(client.documentAtom)?.revision.order).toEqual([
      "c1",
      "c3",
      "k7f2",
    ]);
    expect(store.get(client.runtimeAtom)).toBeNull();
    expect(
      store.get(client.executionsAtom).runs.has(runId("run-scratch")),
    ).toBe(true);
    expect(store.get(client.resultsAtom).size).toBe(3);
    current.abort();
    expect(store.get(client.documentAtom)).toBeNull();
    expect(store.get(client.executionsAtom).runs.size).toBe(0);
    expect(store.get(client.resultsAtom).size).toBe(0);
  });

  it.each([
    ["a malformed native envelope", { event: "marimo", id: "98", data: {} }],
    ["null native event data", { event: "marimo", id: "98", data: null }],
    ["an invalid protocol record", { event: "cell", id: "98", data: {} }],
    ["an undecodable message", "{broken"],
    ["a changed notebook", { event: "notebook", id: "98", data: { notebook } }],
  ])(
    "rebuilds from a fresh snapshot after rejecting %s",
    async (_name, message) => {
      const { connect, opened, client, store, onNotification } = setup();
      connect(lifetime().signal);
      const first = await opened();
      const snapshot = fixtureMessages("notebook-events.sse");
      snapshot.forEach(first.receive);
      expect(store.get(client.documentAtom)).not.toBeNull();
      onNotification.mockClear();

      first.receive(message);
      first.receive(kernelReady);
      expect({
        connection: store.get(client.connectionAtom),
        document: store.get(client.documentAtom),
        attachments: store.get(client.attachmentsAtom),
        aborted: first.signal.aborted,
        notifications: onNotification.mock.calls,
      }).toEqual({
        connection: {
          state: ConnectionState.CLOSED,
          code: "KERNEL_DISCONNECTED",
          reason: "Failed to decode notebook message",
        },
        document: null,
        attachments: [],
        aborted: true,
        notifications: [],
      });

      await client.reconnect();
      const second = await opened();
      expect(second.cursor).toBeNull();
      snapshot.forEach(second.receive);
      expect(store.get(client.documentAtom)?.revision.notebook_id).toBe("n1");
      expect(store.get(client.connectionAtom)).toEqual({
        state: ConnectionState.OPEN,
      });
    },
  );

  it.each([
    [
      "a final close",
      {
        state: ConnectionState.CLOSED,
        code: "KERNEL_DISCONNECTED",
        reason: "not authorized",
      },
    ],
    ["the host giving up", undefined],
  ] as const)(
    "shows the stop after %s and resumes on an explicit reconnect",
    async (_name, status) => {
      const { connect, opened, attempts, client, store, checkHealth } = setup();
      connect(lifetime().signal);
      const first = await opened();
      first.receive({ event: "ready", id: "5", data: {} });
      first.stop(status);
      await vi.waitFor(() =>
        expect(store.get(client.connectionAtom)).toEqual(
          status ?? {
            state: ConnectionState.CLOSED,
            code: "KERNEL_DISCONNECTED",
            reason: "kernel not found",
          },
        ),
      );
      expect(attempts).toHaveLength(1);
      await client.reconnect();
      expect(checkHealth).toHaveBeenCalledOnce();
      expect((await opened()).cursor).toBe("5");
    },
  );

  it("does not revive an aborted lifetime when a manual health check finishes", async () => {
    const { connect, opened, attempts, client, checkHealth } = setup();
    const health = new Deferred<boolean>();
    checkHealth.mockReturnValue(health.promise);
    const current = lifetime();
    connect(current.signal);
    const first = await opened();
    first.stop({
      state: ConnectionState.CLOSED,
      code: "KERNEL_DISCONNECTED",
      reason: "",
    });
    await vi.waitFor(() => expect(checkHealth).not.toHaveBeenCalled());
    const attempt = client.reconnect();
    current.abort();
    health.resolve(true);
    await attempt;
    expect(attempts).toHaveLength(1);
  });

  it("discards an interrupted snapshot before a manual reconnect", async () => {
    const { connect, opened, client, store } = setup();
    connect(lifetime().signal);
    const first = await opened();
    const snapshot = fixtureEvents("notebook-events.sse");
    for (const event of snapshot) {
      if (event.event === "ready") {
        break;
      }
      first.receive(event);
    }
    first.stop();
    await vi.waitFor(() =>
      expect(store.get(client.connectionAtom).state).toBe(
        ConnectionState.CLOSED,
      ),
    );

    await client.reconnect();
    const second = await opened();
    expect(second.cursor).toBeNull();
    for (const event of snapshot) {
      if (event.event === "notebook") {
        second.receive(event);
      }
      if (event.event === "document") {
        second.receive({
          ...event,
          data: { document: { ...event.data.document, order: [] } },
        });
      }
    }
    second.receive({ event: "ready", id: "100", data: {} });
    expect({
      connection: store.get(client.connectionAtom),
      order: store.get(client.documentAtom)?.revision.order,
      attachments: store.get(client.attachmentsAtom),
    }).toEqual({
      connection: { state: ConnectionState.OPEN },
      order: [],
      attachments: [],
    });
  });

  it("does not connect after abort", async () => {
    const { connect, attempts, client, store } = setup();
    const current = lifetime();
    connect(current.signal);
    current.abort();
    await client.reconnect();
    await new Promise((resolve) => setTimeout(resolve, 10));
    expect(attempts).toHaveLength(0);
    expect(store.get(client.connectionAtom)).toEqual({
      state: ConnectionState.NOT_STARTED,
    });
  });

  it("forwards notifications for the current lifetime only", async () => {
    const { connect, opened, onNotification } = setup();
    const first = lifetime();
    connect(first.signal);
    const earlier = await opened();
    first.abort();
    connect(lifetime().signal);
    const current = await opened();
    earlier.receive(kernelReady);
    current.receive({
      event: "marimo",
      data: { marimo: { op: "reload" } },
    });
    expect(onNotification).toHaveBeenCalledExactlyOnceWith({
      data: { op: "reload" },
    });
  });

  it("delivers startup notifications immediately and snapshot notifications after the document", async () => {
    const { connect, opened, onNotification, client, store } = setup();
    connect(lifetime().signal);
    const { receive } = await opened();
    const startup = { op: "startup-progress", phase: "starting-kernel" };
    receive({ event: "marimo", data: { marimo: startup } });
    expect(onNotification).toHaveBeenCalledExactlyOnceWith({ data: startup });
    onNotification.mockClear();

    const snapshot = fixtureMessages("notebook-events.sse");
    const readyIndex = snapshot.findIndex((event) => event.event === "ready");
    snapshot.slice(0, readyIndex).forEach(receive);
    const cellOutput = { op: "pdb-output", cell_id: "c1", entries: [] };
    receive(kernelReady);
    receive({ event: "marimo", data: { marimo: cellOutput } });
    expect(onNotification).not.toHaveBeenCalled();
    onNotification.mockImplementation(() => {
      expect(store.get(client.documentAtom)?.revision.order).toContain("c1");
    });

    receive(snapshot[readyIndex]);
    expect(onNotification.mock.calls).toEqual([
      [{ data: kernelReady.data.marimo }],
      [{ data: cellOutput }],
    ]);
  });

  it("discards notifications from a snapshot interrupted by a dropped connection", async () => {
    vi.useFakeTimers();
    const { connect, opened, onNotification } = setup();
    connect(lifetime().signal);
    const first = await opened();
    first.receive({ event: "notebook", data: { notebook } });
    first.receive(kernelReady);
    expect(onNotification).not.toHaveBeenCalled();
    first.drop();
    await backoff();

    const next = await opened();
    fixtureMessages("notebook-events.sse").forEach(next.receive);
    expect(onNotification).not.toHaveBeenCalled();
  });

  it("stops delivering snapshot notifications when a callback disconnects", async () => {
    const { connect, opened, onNotification } = setup();
    const current = lifetime();
    connect(current.signal);
    const { receive } = await opened();
    receive({ event: "notebook", data: { notebook } });
    receive(kernelReady);
    receive({ event: "marimo", data: { marimo: { op: "reload" } } });
    onNotification.mockImplementationOnce(() => current.abort());

    receive({ event: "ready", id: "1", data: {} });
    expect(onNotification).toHaveBeenCalledExactlyOnceWith({
      data: kernelReady.data.marimo,
    });
  });

  it("delivers the rest of a snapshot when a notification callback throws", async () => {
    const { connect, opened, onNotification } = setup();
    connect(lifetime().signal);
    const { receive } = await opened();
    receive({ event: "notebook", data: { notebook } });
    receive(kernelReady);
    const reload = { op: "reload" };
    receive({ event: "marimo", data: { marimo: reload } });
    const error = new Error("notification failed");
    onNotification.mockImplementationOnce(() => {
      throw error;
    });
    const report = vi
      .spyOn(globalThis, "queueMicrotask")
      .mockImplementation(vi.fn());
    onTestFinished(() => report.mockRestore());

    receive({ event: "ready", id: "1", data: {} });
    expect(onNotification.mock.calls).toEqual([
      [{ data: kernelReady.data.marimo }],
      [{ data: reload }],
    ]);
    expect(report).toHaveBeenCalledOnce();
    expect(report.mock.calls[0][0]).toThrow(error);
  });
});

describe("NotebookReplica attachments", () => {
  const [browser, agent] = fixtureEvents("notebook-events.sse").flatMap(
    (event) => (event.event === "attachment" ? [event.data.attachment] : []),
  );

  async function open() {
    const result = setup();
    result.connect(lifetime().signal);
    return { ...result, attempt: await result.opened() };
  }

  it("publishes a complete snapshot and applies live changes independently of kernel readiness", async () => {
    const { client, store, attempt } = await open();
    const snapshot = fixtureMessages("notebook-events.sse");
    const readyIndex = snapshot.findIndex((event) => event.event === "ready");
    snapshot.slice(0, readyIndex).forEach(attempt.receive);
    expect(store.get(client.attachmentsAtom)).toEqual([]);
    snapshot.slice(readyIndex).forEach(attempt.receive);
    expect(store.get(client.attachmentsAtom)).toEqual([browser, agent]);
    const renamed = { ...agent, name: "Renamed agent" };
    attempt.receive({
      event: "attachment",
      id: "98",
      data: { attachment: renamed },
    });
    attempt.receive({
      event: "attachment.removed",
      id: "99",
      data: { id: browser.id },
    });
    expect(store.get(client.attachmentsAtom)).toEqual([renamed]);
    attempt.receive(kernelReady);
    expect(store.get(client.attachmentsAtom)).toEqual([renamed]);
    attempt.receive({
      event: "attachment.removed",
      id: "100",
      data: { id: agent.id },
    });
    expect(store.get(client.attachmentsAtom)).toEqual([]);
  });

  it.each(["automatic", "manual"])(
    "preserves an incomplete live document across %s reconnect and waits for replay ready",
    async (recovery) => {
      vi.useFakeTimers();
      const { client, store, attempt, opened } = await open();
      expect(attempt.cursor).toBeNull();
      fixtureMessages("notebook-events.sse").forEach(attempt.receive);
      const confirmed = store.get(client.documentAtom);
      const edits = fixtureMessages("edits.sse");
      edits.slice(0, 3).forEach(attempt.receive);
      const renamed = { ...agent, name: "Renamed agent" };
      attempt.receive({
        event: "attachment",
        id: "112a",
        data: { attachment: renamed },
      });
      expect(store.get(client.attachmentsAtom)).toEqual([browser, renamed]);
      if (recovery === "automatic") {
        attempt.drop();
        await backoff();
      } else {
        attempt.stop();
        await vi.advanceTimersByTimeAsync(0);
        await client.reconnect();
      }
      expect(store.get(client.attachmentsAtom)).toEqual([]);
      const replay = await opened();
      expect(replay.cursor).toBe("112a");
      expect(store.get(client.attachmentsAtom)).toEqual([]);
      expect(store.get(client.documentAtom)).toBe(confirmed);
      edits.slice(3).forEach(replay.receive);
      replay.receive({
        event: "attachment.removed",
        id: "115",
        data: { id: browser.id },
      });
      expect(store.get(client.attachmentsAtom)).toEqual([]);
      replay.receive({ event: "ready", id: "116", data: {} });
      expect(store.get(client.attachmentsAtom)).toEqual([renamed]);
      const revisions = fixtureEvents("edits.sse").flatMap((event) =>
        event.event === "document" ? [event.data.document] : [],
      );
      expect(store.get(client.documentAtom)?.revision).toEqual(
        revisions.at(-1),
      );
    },
  );

  it("keeps presence hidden across a second disconnect until an empty replay is ready", async () => {
    vi.useFakeTimers();
    const { client, store, attempt, opened } = await open();
    fixtureMessages("notebook-events.sse").forEach(attempt.receive);
    const confirmed = store.get(client.documentAtom);
    attempt.drop();
    await backoff();
    const replay = await opened();
    replay.receive({
      event: "attachment.removed",
      id: "98",
      data: { id: browser.id },
    });
    expect(store.get(client.attachmentsAtom)).toEqual([]);
    replay.drop();
    await backoff();
    const resumed = await opened();
    expect(resumed.cursor).toBe("98");
    expect(store.get(client.documentAtom)).toBe(confirmed);
    expect(store.get(client.attachmentsAtom)).toEqual([]);
    expect(store.get(client.notebookAtom)).toBeNull();
    resumed.receive({ event: "ready", id: "98", data: {} });
    expect(store.get(client.attachmentsAtom)).toEqual([agent]);
    expect(store.get(client.notebookAtom)?.id).toBe("n1");
  });

  it.each(["drop", "stop", "removed", "abort"])(
    "clears presence on %s and ignores messages after disposal",
    async (reason) => {
      vi.useFakeTimers();
      const current = lifetime();
      const result = setup();
      result.connect(current.signal);
      const { client, store } = result;
      const attempt = await result.opened();
      fixtureMessages("notebook-events.sse").forEach(attempt.receive);
      expect(store.get(client.attachmentsAtom)).toEqual([browser, agent]);
      switch (reason) {
        case "drop":
          attempt.drop();
          await backoff();
          break;
        case "stop":
          attempt.stop({
            state: ConnectionState.CLOSED,
            code: "KERNEL_DISCONNECTED",
            reason: "not authorized",
          });
          await vi.advanceTimersByTimeAsync(0);
          break;
        case "removed":
          attempt.receive({
            event: "notebook.removed",
            id: "98",
            data: { id: "n1" },
          });
          break;
        default:
          current.abort();
      }
      expect(store.get(client.attachmentsAtom)).toEqual([]);
      current.abort();
      fixtureMessages("notebook-events.sse").forEach(attempt.receive);
      expect(store.get(client.attachmentsAtom)).toEqual([]);
    },
  );
});

describe("stream batching", () => {
  it.each([false, true])(
    "publishes once per frame (hidden: %s)",
    async (hidden) => {
      const { client, connect, opened, store } = setup({ batched: true });
      connect(lifetime().signal);
      const { receive } = await opened();
      fixtureMessages("notebook-events.sse").forEach(receive);
      client.flush();
      vi.useFakeTimers();
      const visibility = vi
        .spyOn(document, "hidden", "get")
        .mockReturnValue(hidden);
      onTestFinished(() => visibility.mockRestore());
      const changed = vi.fn();
      const unsubscribe = store.sub(client.executionsAtom, changed);
      onTestFinished(unsubscribe);
      const before = store.get(client.executionsAtom);
      fixtureMessages("run-cells.sse").forEach(receive);
      expect(store.get(client.executionsAtom)).toBe(before);
      expect(changed).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(32);
      expect(changed).toHaveBeenCalledTimes(1);
      expect(store.get(client.executionsAtom)).not.toBe(before);
      await vi.advanceTimersByTimeAsync(32);
      expect(changed).toHaveBeenCalledTimes(1);
    },
  );

  it("matches per-event reduction and preserves observer order and live flags", async () => {
    const batched = setup({ batched: true });
    const immediate = setup();
    const batchedCalls: unknown[] = [];
    const immediateCalls: unknown[] = [];
    for (const [test, calls] of [
      [batched, batchedCalls],
      [immediate, immediateCalls],
    ] as const) {
      const disconnect = test.client.connect(test.backend, {
        onNotification: (value) => calls.push(value),
        onExecution: (record, changed) => calls.push([record, changed]),
        onOutput: (output, record) => calls.push([output, record]),
        onItem: (record, item, live) => calls.push([record, item, live]),
      });
      onTestFinished(disconnect);
      const { receive } = await test.opened();
      fixtureMessages("notebook-events.sse").forEach(receive);
      test.client.flush();
      calls.length = 0;
      for (const event of fixtureMessages("run-cells.sse")) {
        receive(event);
        receive({ event: "marimo", data: { marimo: { op: "marker" } } });
      }
      test.client.flush();
    }
    expect(batched.store.get(batched.client.executionsAtom)).toEqual(
      immediate.store.get(immediate.client.executionsAtom),
    );
    expect(batchedCalls).toEqual(immediateCalls);
  });

  it("discards scheduled work when disconnected", async () => {
    const { client, connect, opened, store, onNotification } = setup({
      batched: true,
    });
    const controller = lifetime();
    connect(controller.signal);
    const { receive } = await opened();
    vi.useFakeTimers();
    receive({ event: "notebook", data: { notebook } });
    receive(kernelReady);
    controller.abort();
    await vi.advanceTimersByTimeAsync(32);
    expect(store.get(client.notebookAtom)).toBeNull();
    expect(onNotification).not.toHaveBeenCalled();
  });

  it("stops a batch at a malformed event", async () => {
    const { client, connect, opened, store, onNotification } = setup({
      batched: true,
    });
    connect(lifetime().signal);
    const { receive } = await opened();
    receive({ event: "notebook", data: { notebook } });
    receive({ event: "ready", id: "1", data: {} });
    receive({ event: "marimo", data: null });
    receive(kernelReady);
    client.flush();
    expect(store.get(client.connectionAtom).state).toBe(ConnectionState.CLOSED);
    expect(store.get(client.notebookAtom)).toBeNull();
    expect(onNotification).not.toHaveBeenCalled();
  });
});

it("does not revive connection status when a queued observer disconnects during stream failure", async () => {
  const { client, connect, opened, store, onNotification } = setup({
    batched: true,
  });
  const controller = lifetime();
  connect(controller.signal);
  onNotification.mockImplementation(() => controller.abort());
  const { receive, stop } = await opened();
  receive(kernelReady);
  stop();
  await vi.waitFor(() => expect(onNotification).toHaveBeenCalledTimes(1));
  expect(store.get(client.connectionAtom)).toEqual({
    state: ConnectionState.NOT_STARTED,
  });
});

it.each([false, true])(
  "retains an intermediate matching analysis as stale (previous analysis: %s)",
  async (hasPrevious) => {
    const results = [];
    for (const batched of [false, true]) {
      const { client, connect, opened, store } = setup({ batched });
      connect(lifetime().signal);
      const { receive } = await opened();
      fixtureMessages("notebook-events.sse").forEach(receive);
      client.flush();
      const document = store.get(client.documentAtom)!;
      const base = {
        notebook_id: document.revision.notebook_id,
        document_etag: document.revision.etag,
        cells: {},
      };
      if (hasPrevious) {
        receive({ event: "analysis", data: { analysis: base } });
        client.flush();
      }
      const changed = vi.fn();
      onTestFinished(store.sub(client.analysisAtom, changed));
      const analysis = {
        ...base,
        cells: { c1: { defs: ["x"], refs: [], parents: [], diagnostics: [] } },
      };
      receive({ event: "analysis", data: { analysis } });
      receive({
        event: "document",
        data: {
          document: {
            ...document.revision,
            etag: "next-revision",
            version: document.revision.version + 1,
          },
        },
      });
      client.flush();
      results.push(store.get(client.analysisAtom));
      expect(store.get(client.analysisAtom)).toEqual({
        freshness: "stale",
        analysis,
        document,
      });
      expect(changed).toHaveBeenCalledTimes(batched ? 1 : 2);
    }
    expect(results[1]).toEqual(results[0]);
  },
);
