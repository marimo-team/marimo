/* Copyright 2026 Marimo. All rights reserved. */
// @vitest-environment jsdom

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cellId } from "@/__tests__/branded";
import PreviewPage from "@/components/pages/deferred-preview";
import { TooltipProvider } from "@/components/ui/tooltip";
import { Deferred } from "@/utils/Deferred";
import { platformAtom } from "../../config/config";
import { createNotebookReplica } from "../../notebook/replica";
import {
  fakeBackend,
  fixtureEvents,
  type FakeRun,
} from "../../notebook/replica/__tests__/fixtures";
import { RuntimeManager } from "../../runtime/runtime";
import { emptySnapshot } from "../../transports/static";
import { activeNotebookReplicaAtom } from "../active-notebook";
import {
  admitPreview,
  deferredPreviewAtom,
  firstRunAtom,
  runAfterAttach,
  type PreviewHost,
} from "../deferred-preview";

const events = fixtureEvents("notebook-events.sse");
const cells = events.flatMap((e) =>
  e.event === "cell" ? [{ ...e.data.cell, etag: "embedded" }] : [],
);
const snapshot = {
  ...emptySnapshot("embedded"),
  cells,
  document: {
    ...emptySnapshot("embedded").document,
    order: cells.map((c) => c.id),
  },
};
const live = { notebookKey: "book", url: "http://localhost/" };

function mountPreview() {
  const store = createStore();
  const ready = new Deferred<typeof live>();
  const open = vi.fn<PreviewHost["open"]>().mockReturnValue(ready.promise);
  const preview = { host: { notebookKey: "book", open }, snapshot };
  const init = vi
    .spyOn(RuntimeManager.prototype, "initDeferred")
    .mockResolvedValue();
  store.set(platformAtom, "linux");
  store.set(deferredPreviewAtom, preview);
  const view = render(
    <Provider store={store}>
      <TooltipProvider>
        <PreviewPage preview={preview} />
      </TooltipProvider>
    </Provider>,
  );
  const button = screen.getAllByTestId("run-button")[1];
  return { store, init, open, ready, button, view };
}

afterEach(() => vi.restoreAllMocks());

describe("deferred editor", () => {
  it.each(["click", "shortcut"])(
    "opens once on the first %s",
    async (gesture) => {
      const { store, init, open, ready, button } = mountPreview();
      const code = screen.getByDisplayValue("x = 21");
      expect(open).not.toHaveBeenCalled();
      expect(init).not.toHaveBeenCalled();
      if (gesture === "click") {
        fireEvent.click(button);
      } else {
        fireEvent.keyDown(code, { key: "Enter", ctrlKey: true });
      }
      fireEvent.click(button);
      expect(open).toHaveBeenCalledOnce();
      expect(init).not.toHaveBeenCalled();
      ready.resolve(live);
      await waitFor(() => expect(store.get(deferredPreviewAtom)).toBeNull());
      expect(init).toHaveBeenCalledOnce();
      expect(store.get(firstRunAtom)).toMatchObject({ id: "c3" });
    },
  );

  it("allows retry after admission fails, and cancels on navigation", async () => {
    const { store, init, open, ready, button, view } = mountPreview();
    open.mockRejectedValueOnce(new Error("Denied"));
    fireEvent.click(button);
    await screen.findByRole("alert");
    fireEvent.click(button);
    view.unmount();
    expect(open.mock.calls[1][0].aborted).toBe(true);
    ready.resolve(live);
    await ready.promise;
    expect(init).not.toHaveBeenCalled();
    expect(store.get(firstRunAtom)).toBeNull();
  });

  it.each([
    { code: null },
    { config: { ...cells[1].config, disabled: true } },
    { id: cellId("removed") },
  ])("refuses an unavailable cell before admission (%o)", async (change) => {
    const open = vi.fn<PreviewHost["open"]>();
    const preview = {
      host: { notebookKey: "book", open },
      snapshot: { ...snapshot, cells: [{ ...cells[1], ...change }] },
    };
    await expect(
      admitPreview(preview, cells[1].id, new AbortController().signal),
    ).rejects.toThrow("cannot run");
    expect(open).not.toHaveBeenCalled();
  });

  it("keeps the preview available for a retry after a failed capability check", async () => {
    const { store, init, ready, button, open } = mountPreview();
    init.mockRejectedValueOnce(new Error("Timed out"));
    ready.resolve(live);
    fireEvent.click(button);
    await screen.findByText("Timed out");
    expect(store.get(firstRunAtom)).toBeNull();
    expect(store.get(deferredPreviewAtom)).not.toBeNull();
    fireEvent.click(button);
    await waitFor(() => expect(store.get(deferredPreviewAtom)).toBeNull());
    expect(open).toHaveBeenCalledTimes(2);
    expect(store.get(firstRunAtom)).toMatchObject({ id: "c3" });
  });

  it("refuses admission to another notebook", async () => {
    const { init, ready, button } = mountPreview();
    fireEvent.click(button);
    ready.resolve({ ...live, notebookKey: "other" });
    await screen.findByText(/active notebook changed/);
    expect(init).not.toHaveBeenCalled();
  });
});

function attach() {
  const store = createStore();
  const replica = createNotebookReplica(store);
  store.set(activeNotebookReplicaAtom, replica);
  store.set(firstRunAtom, { snapshot, id: cellId("c3") });
  const run = vi.fn<FakeRun>().mockRejectedValue(new Error("Lost reply"));
  const runtime = new Deferred<void>();
  const disconnect = replica.connect(
    fakeBackend({
      run,
      transport: async ({ signal }, handlers) => {
        handlers.open();
        for (const event of events) {
          if (event.event === "runtime") {
            continue;
          }
          if (["notebook", "cell", "document", "ready"].includes(event.event)) {
            handlers.message(event);
          }
          if (event.event === "ready") {
            break;
          }
        }
        await runtime.promise;
        const ready = events.find((e) => e.event === "runtime");
        if (ready && !signal.aborted) {
          handlers.message(ready);
          await new Promise<void>((resolve) =>
            signal.addEventListener("abort", () => resolve()),
          );
        }
      },
    }),
    { onNotification: vi.fn() },
  );
  const gesture = { current: store.get(firstRunAtom) };
  return { store, replica, run, runtime, disconnect, gesture };
}

it("waits past document ready and never replays an uncertain Run", async () => {
  const { store, replica, runtime, run, disconnect, gesture } = attach();
  const { signal } = new AbortController();
  try {
    const first = runAfterAttach(store, gesture, signal);
    const duplicate = runAfterAttach(store, gesture, signal);
    await vi.waitFor(() =>
      expect(store.get(replica.documentAtom)).not.toBeNull(),
    );
    expect(run).not.toHaveBeenCalled();
    runtime.resolve();
    await expect(first).rejects.toThrow("Lost reply");
    await duplicate;
    await runAfterAttach(store, gesture, signal);
    expect(run).toHaveBeenCalledExactlyOnceWith("n1", {
      cells: [
        {
          id: "c3",
          etag: store.get(replica.documentAtom)?.cells.get(cellId("c3"))?.etag,
        },
      ],
      signal,
    });
  } finally {
    disconnect();
  }
});

it.each([
  { code: "pass" },
  { name: "renamed" },
  { code: null },
  { config: { ...cells[0].config, disabled: true } },
])("refuses changed dependencies (%o)", async (change) => {
  const { store, runtime, run, disconnect, gesture } = attach();
  gesture.current = {
    id: cellId("c3"),
    snapshot: {
      ...snapshot,
      cells: [{ ...cells[0], ...change }, ...cells.slice(1)],
    },
  };
  try {
    runtime.resolve();
    await expect(
      runAfterAttach(store, gesture, new AbortController().signal),
    ).rejects.toThrow("has changed");
    expect(run).not.toHaveBeenCalled();
  } finally {
    disconnect();
  }
});

it("refuses changed cell order even when every cell matches", async () => {
  const { store, runtime, run, disconnect, gesture } = attach();
  gesture.current = {
    id: cellId("c3"),
    snapshot: {
      ...snapshot,
      document: {
        ...snapshot.document,
        order: snapshot.document.order.toReversed(),
      },
    },
  };
  try {
    runtime.resolve();
    await expect(
      runAfterAttach(store, gesture, new AbortController().signal),
    ).rejects.toThrow("has changed");
    expect(run).not.toHaveBeenCalled();
  } finally {
    disconnect();
  }
});

it.each([403, 412, 503])(
  "never resubmits a rejected run (%i)",
  async (status) => {
    const { store, runtime, run, disconnect, gesture } = attach();
    const { signal } = new AbortController();
    run.mockResolvedValue({
      ok: false,
      status,
      problem: {
        type: "unknown",
        uri: "about:blank",
        title: "Run refused",
        status,
      },
    });
    try {
      runtime.resolve();
      await expect(runAfterAttach(store, gesture, signal)).rejects.toThrow(
        "Run refused",
      );
      await runAfterAttach(store, gesture, signal);
      expect(run).toHaveBeenCalledOnce();
    } finally {
      disconnect();
    }
  },
);

it("cancels a pending run before runtime readiness", async () => {
  const { store, runtime, run, disconnect, gesture } = attach();
  const controller = new AbortController();
  try {
    const first = runAfterAttach(store, gesture, controller.signal);
    controller.abort();
    runtime.resolve();
    await expect(first).rejects.toMatchObject({ name: "AbortError" });
    expect(run).not.toHaveBeenCalled();
  } finally {
    disconnect();
  }
});
