/* Copyright 2026 Marimo. All rights reserved. */
// @vitest-environment jsdom

import { act, renderHook } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import type { PropsWithChildren } from "react";
import { beforeEach, describe, expect, it, vi, onTestFinished } from "vitest";
import { type NotebookTransport, StreamStopped } from "@marimo-team/client";
import type { AttachmentOutput } from "@marimo-team/client/protocol";
import { ConnectionState } from "../types";
import { createEditorBackend } from "../backend";
import { useNotebookReplica } from "../useNotebookReplica";
import {
  fakeBackend,
  fixtureMessages,
} from "../../notebook/replica/__tests__/fixtures";
import { mockAnimationFrames } from "@/__mocks__/animation-frames";
import { runId } from "@/__tests__/branded";
import {
  runHistoryAtom,
  hostTimeOriginAtom,
} from "@/components/tracing/run-history-store";
import { useNotebookAttachments } from "@/core/notebook";
import { appConfigAtom } from "@/core/config/config";
import { configurationAtom } from "@/core/config/configuration";
import {
  activeNotebookReplicaAtom,
  activeNotebookFrameAtom,
} from "../active-notebook";

vi.mock("../backend", () => ({ createEditorBackend: vi.fn() }));

/** A host-framed native notification. */
const notification = {
  event: "marimo",
  data: { marimo: { op: "reload" } },
};

/** A transport whose connections the test drives. */
function makeTransport() {
  const opened: {
    signal: AbortSignal;
    open(): void;
    stop(): void;
    receive(message: unknown): void;
  }[] = [];
  const transport: NotebookTransport = ({ signal }, handlers) =>
    new Promise((resolve, reject) => {
      opened.push({
        signal,
        open: handlers.open,
        receive: handlers.message,
        stop: () => reject(new StreamStopped("closed")),
      });
      signal.addEventListener("abort", () => resolve(), { once: true });
    });
  return {
    transport,
    opened,
    /** Open the latest connection and deliver a host-framed notification. */
    notify: () => opened.at(-1)?.receive(notification),
  };
}

function setup(strict = false) {
  const store = createStore();
  const options = {
    static: false,
    snapshot: null,
    transportType: "websocket" as const,
    url: () => "ws://localhost/ws",
    headers: () => ({}),
    notebookUrl: (id: string) => new URL(`http://localhost/notebooks/${id}`),
    waitUntilReady: async () => undefined,
    checkHealth: async () => true,
    onNotification: vi.fn(),
    onExecution: vi.fn(),
  };
  const wrapper = ({ children }: PropsWithChildren) => (
    <Provider store={store}>{children}</Provider>
  );
  const hook = renderHook((props) => useNotebookReplica(props), {
    initialProps: options,
    reactStrictMode: strict,
    wrapper,
  });
  return { ...hook, options, store };
}

beforeEach(() => {
  vi.mocked(createEditorBackend).mockReset();
});

describe("useNotebookReplica", () => {
  it("exposes host presence to the UI without waiting for kernel-ready", async () => {
    const fake = makeTransport();
    vi.mocked(createEditorBackend).mockReturnValue(
      fakeBackend({ transport: fake.transport }),
    );
    const { result, store, unmount } = setup();
    const attachments = renderHook(
      () => ({
        all: useNotebookAttachments(),
        agents: useNotebookAttachments("agent"),
      }),
      {
        wrapper: ({ children }: PropsWithChildren) => (
          <Provider store={store}>{children}</Provider>
        ),
      },
    );
    await act(async () => Promise.resolve());
    expect(store.get(activeNotebookReplicaAtom)).toBe(result.current);
    const [connection] = fake.opened;
    const receive = (message: unknown) => {
      connection.receive(message);
    };
    act(() => {
      connection.open();
      fixtureMessages("notebook-events.sse").forEach(receive);
    });
    expect(attachments.result.current.agents).toEqual([
      {
        id: "a2",
        notebook_id: "n1",
        identity: null,
        kind: "agent",
        name: "Notebook CLI",
        created_at: "2026-10-01T09:20:03Z",
      },
    ] satisfies AttachmentOutput[]);
    expect(attachments.result.current.all).toEqual(
      store.get(result.current.attachmentsAtom),
    );
    expect(attachments.result.current.all.length).toBeGreaterThan(
      attachments.result.current.agents.length,
    );
    const agents = attachments.result.current.agents;
    const browser = attachments.result.current.all.find(
      (attachment) => attachment.kind === "browser",
    )!;
    act(() =>
      receive({
        event: "attachment",
        data: { attachment: { ...browser, name: "Firefox" } },
      }),
    );
    expect(attachments.result.current.agents).toBe(agents);

    const renamedAgent = { ...agents[0], name: "Renamed agent" };
    act(() =>
      receive({
        event: "attachment",
        data: { attachment: renamedAgent },
      }),
    );
    expect(attachments.result.current.agents).toEqual([renamedAgent]);

    unmount();
    expect(store.get(activeNotebookReplicaAtom)).toBeNull();
    expect(attachments.result.current).toEqual({ all: [], agents: [] });
    attachments.unmount();
  });

  it("uses current callbacks and URL providers without reconnecting on a rerender", async () => {
    const fake = makeTransport();
    vi.mocked(createEditorBackend).mockReturnValue(
      fakeBackend({ transport: fake.transport }),
    );
    const { rerender, options, unmount } = setup();
    await act(async () => Promise.resolve());
    const onNotification = vi.fn();
    rerender({ ...options, onNotification, url: () => "ws://redirected/ws" });
    act(() => {
      fake.notify();
    });
    expect(options.onNotification).not.toHaveBeenCalled();
    expect(onNotification).toHaveBeenCalledExactlyOnceWith({
      data: { op: "reload" },
    });
    const [{ url }] = vi.mocked(createEditorBackend).mock.calls[0];
    expect(url()).toBe("ws://redirected/ws");
    expect(fake.opened).toHaveLength(1);
    unmount();
  });

  it("follows only the active connection under Strict Mode", async () => {
    const fake = makeTransport();
    vi.mocked(createEditorBackend).mockReturnValue(
      fakeBackend({ transport: fake.transport }),
    );
    const { result, store, options, unmount } = setup(true);
    await act(async () => Promise.resolve());
    const live = fake.opened.filter((attempt) => !attempt.signal.aborted);
    expect(live).toHaveLength(1);
    const [active] = live;
    act(() => active.open());
    expect(store.get(result.current.connectionAtom)).toEqual({
      state: ConnectionState.OPEN,
    });
    act(() => {
      fake.opened.forEach((attempt) => attempt.receive(notification));
    });
    expect(options.onNotification).toHaveBeenCalledOnce();
    unmount();
    expect(active.signal.aborted).toBe(true);
    const attempts = fake.opened.length;
    await result.current.reconnect();
    expect(fake.opened).toHaveLength(attempts);
  });
});

it("publishes views once per frame while delivering notifications immediately", async () => {
  const advanceFrame = mockAnimationFrames();
  const fake = makeTransport();
  vi.mocked(createEditorBackend).mockReturnValue(
    fakeBackend({ transport: fake.transport }),
  );
  const { result, options, store, unmount } = setup();
  onTestFinished(unmount);
  await act(async () => Promise.resolve());
  const [connection] = fake.opened;
  act(() => {
    connection.open();
    fixtureMessages("notebook-events.sse").forEach(connection.receive);
  });
  act(advanceFrame);
  const changed = vi.fn();
  const frame = store.get(activeNotebookFrameAtom)!;
  onTestFinished(store.sub(frame.executionsAtom, changed));
  options.onNotification.mockClear();
  act(() => {
    fixtureMessages("run-cells.sse").forEach(connection.receive);
    connection.receive(notification);
  });
  expect(changed).not.toHaveBeenCalled();
  expect(options.onNotification).toHaveBeenCalledOnce();
  expect(store.get(result.current.executionsAtom)).not.toBe(
    store.get(frame.executionsAtom),
  );
  expect(
    store.get(runHistoryAtom).get(runId("run-cells"))?.run?.state.status,
  ).toBe("completed");
  act(advanceFrame);
  expect(changed).toHaveBeenCalledTimes(1);
  expect(options.onNotification).toHaveBeenCalledExactlyOnceWith({
    data: { op: "reload" },
  });
});

it("updates notebook config from its hierarchy snapshot and clears it on unmount", async () => {
  const advanceFrame = mockAnimationFrames();
  const fake = makeTransport();
  vi.mocked(createEditorBackend).mockReturnValue(
    fakeBackend({ transport: fake.transport }),
  );
  const { store, unmount } = setup();
  await act(async () => Promise.resolve());
  const [connection] = fake.opened;
  act(() => {
    connection.open();
    fixtureMessages("notebook-events.sse").forEach(connection.receive);
    connection.receive({
      event: "marimo.configuration",
      data: {
        "marimo.configuration": {
          effective_config: {
            display: { notebook_width: "full" },
            runtime: { sql_output: "native" },
          },
          source_values: {},
          sources: [],
          provenance: [],
        },
      },
    });
  });
  act(advanceFrame);
  expect(store.get(appConfigAtom).width).toBe("full");
  expect(store.get(appConfigAtom).sql_output).toBe("native");
  expect(store.get(configurationAtom)).not.toBeNull();
  unmount();
  expect(store.get(configurationAtom)).toBeNull();
});

it("ignores starts delivered in snapshots and replays when calibrating the timeline", async () => {
  const fake = makeTransport();
  vi.mocked(createEditorBackend).mockReturnValue(
    fakeBackend({ transport: fake.transport }),
  );
  const { result, store, unmount } = setup();
  onTestFinished(unmount);
  await act(async () => Promise.resolve());
  const [first] = fake.opened;
  const origin = () => store.get(hostTimeOriginAtom);
  first.open();
  fixtureMessages("notebook-events.sse").forEach(first.receive);
  expect(origin()).toBeNull();

  const events = fixtureMessages("run-cells.sse");
  // e12 starts live. e13 is queued when this connection closes.
  events.slice(0, 5).forEach(first.receive);
  expect(origin()).not.toBeNull();
  await act(async () => first.stop());
  expect(origin()).toBeNull();
  await result.current.reconnect();

  const second = fake.opened[1];
  second.open();
  events.slice(5, 8).forEach(second.receive);
  second.receive({ event: "ready", id: "107", data: {} });
  expect(origin()).toBeNull();
  // Re-reporting the same running execution after ready cannot date its start.
  second.receive({ ...events[7], id: "108" });
  expect(origin()).toBeNull();
});
