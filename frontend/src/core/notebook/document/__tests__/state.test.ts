/* Copyright 2026 Marimo. All rights reserved. */

import { atom, createStore } from "jotai/vanilla";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Document } from "../../replica/resources/document";
import {
  createDocumentState,
  type DocumentEdit,
  type DocumentEditor,
} from "../state";
import { selectCell, selectOrder } from "../select";
import { cell, document, withCells } from "./fixtures";
import { cellId } from "@/__tests__/branded";

const C1 = cellId("c1");
const C2 = cellId("c2");
const C3 = cellId("c3");

const lifetimes: AbortController[] = [];
afterEach(() =>
  lifetimes.splice(0).forEach((controller) => controller.abort()),
);

function setup(initial: Document | null = document()) {
  const store = createStore();
  const source = atom(initial);
  const controller = new AbortController();
  lifetimes.push(controller);
  const model = createDocumentState({
    store,
    source,
    shown: source,
    signal: controller.signal,
  });
  return {
    store,
    source,
    ...model,
    cellAtom: (id: string) => selectCell(model.documentAtom, cellId(id)),
    orderAtom: selectOrder(model.documentAtom),
    abort: () => controller.abort(),
    edit: (callback: DocumentEdit) => store.set(model.editAtom, callback),
  };
}

describe("document model", () => {
  it("distinguishes unavailable changes from an unchanged document", () => {
    const { store, source, changesAtom } = setup(null);
    expect(store.get(changesAtom)).toBeNull();
    store.set(source, document());
    expect(store.get(changesAtom)).toEqual([]);
    store.set(source, null);
    expect(store.get(changesAtom)).toBeNull();
  });

  it("keeps metadata drafts while source is unavailable and follows its return", () => {
    const initial = document();
    const { store, source, cellAtom, changesAtom, edit } = setup(initial);
    edit((tx) => tx.setName(C1, "local name"));
    const hidden = withCells(initial, {
      c1: cell("c1", "", { code: null }),
    });
    store.set(source, hidden);
    expect(store.get(cellAtom("c1"))).toEqual({
      id: "c1",
      code: null,
      name: "local name",
      config: cell("c1", "").config,
    });
    expect(store.get(changesAtom)).toBeNull();

    store.set(
      source,
      withCells(hidden, {
        c1: cell("c1", "updated source", { etag: "latest" }),
      }),
    );
    expect(store.get(changesAtom)).toEqual([
      {
        kind: "replace_cell",
        base_etag: "latest",
        cell: {
          id: "c1",
          code: "updated source",
          name: "local name",
          config: cell("c1", "").config,
        },
      },
    ]);
  });

  it("rejects code edits to withheld cells and accepts edits to empty cells", () => {
    const { edit, store, changesAtom } = setup(
      withCells(document(), {
        c1: cell("c1", "", { code: null }),
        c2: cell("c2", ""),
      }),
    );
    expect(() =>
      edit((tx) => {
        tx.setCode(C2, "partial");
        tx.setCode(C1, "replacement");
      }),
    ).toThrow("withheld");
    expect(store.get(changesAtom)).toEqual([]);
    edit((tx) => tx.setCode(C2, "available"));
    expect(store.get(changesAtom)).toMatchObject([
      { cell: { id: C2, code: "available" } },
    ]);
  });

  it("rebases a local order onto the latest host order and its precondition", () => {
    const { store, source, orderAtom, changesAtom, edit } = setup();
    edit((tx) => tx.setOrder([C2, C1]));
    store.set(
      source,
      withCells(document(), { c3: cell("c3", "new") }, [C1, C3, C2]),
    );
    expect(store.get(orderAtom)).toEqual(["c2", "c1", "c3"]);
    expect(store.get(changesAtom)).toEqual([
      {
        kind: "set_order",
        base_etag: 'order:["c1","c3","c2"]',
        order: ["c2", "c1", "c3"],
      },
    ]);
  });

  it.each(["before", "after"] as const)(
    "appends a creation when its %s anchor was removed remotely",
    (direction) => {
      const { store, source, orderAtom, changesAtom, edit } = setup();
      edit((tx) => tx.createCell({ id: C3, code: "" }, { [direction]: C1 }));
      store.set(source, withCells(document(), { c1: null }));
      expect(store.get(orderAtom)).toEqual(["c2", "c3"]);
      expect(store.get(changesAtom)).toEqual([
        {
          kind: "create_cell",
          cell: {
            id: "c3",
            code: "",
            name: "_",
            config: cell("c3", "").config,
          },
        },
      ]);
    },
  );

  it("brings back a cell deleted earlier in the draft with new content", () => {
    const { store, cellAtom, orderAtom, changesAtom, edit } = setup();
    edit((tx) => tx.deleteCell(C1));
    edit((tx) => tx.createCell({ id: C1, code: "back" }, { after: C2 }));
    expect(store.get(cellAtom("c1"))?.code).toBe("back");
    expect(store.get(orderAtom)).toEqual(["c2", "c1"]);
    expect(store.get(changesAtom)).toEqual([
      {
        kind: "replace_cell",
        base_etag: "c1-etag",
        cell: {
          id: "c1",
          code: "back",
          name: "_",
          config: cell("c1", "").config,
        },
      },
      { kind: "set_order", base_etag: "order-1", order: ["c2", "c1"] },
    ]);
  });

  it("publishes the visible order when an anchor is deleted later in the draft", () => {
    const { store, orderAtom, changesAtom, edit } = setup();
    edit((tx) => {
      tx.setCode(C1, "edited before creation");
      tx.createCell({ id: C3, code: "" }, { after: C1 });
      tx.deleteCell(C1);
    });
    expect(store.get(orderAtom)).toEqual(["c3", "c2"]);
    expect(store.get(changesAtom)).toEqual([
      { kind: "delete_cell", id: "c1", base_etag: "c1-etag" },
      {
        kind: "create_cell",
        cell: { id: C3, code: "", name: "_", config: cell("c3", "").config },
      },
      { kind: "set_order", base_etag: "order-1", order: ["c3", "c2"] },
    ]);
  });

  it("does not release a draft because the host caught up", () => {
    const initial = document();
    const { store, source, cellAtom, edit } = setup(initial);
    edit((tx) => tx.setCode(C1, "local"));
    for (const code of ["local", "later remote edit"]) {
      store.set(source, withCells(initial, { c1: cell("c1", code) }));
      expect(store.get(cellAtom("c1"))?.code).toBe("local");
    }
  });

  it("keeps drafts separate when notebooks reuse cell ids", () => {
    const { store, source, cellAtom, edit } = setup();
    edit((tx) => tx.setCode(C1, "first notebook"));
    store.set(source, document("n2"));
    expect(store.get(cellAtom("c1"))?.code).toBe("x = 1");
    edit((tx) => tx.setCode(C1, "second notebook"));
    store.set(source, document("n1"));
    expect(store.get(cellAtom("c1"))?.code).toBe("first notebook");
    store.set(source, document("n2"));
    expect(store.get(cellAtom("c1"))?.code).toBe("second notebook");
  });

  it("does not repeat a satisfied deletion without mounted readers", () => {
    const { store, source, cellAtom, changesAtom, edit } = setup();
    edit((tx) => {
      tx.deleteCell(C1);
      tx.setCode(C2, "keep this draft");
    });
    const removed = withCells(document(), { c1: null });
    store.set(source, removed);
    // No reads between snapshots: reconciliation must observe the removal.
    store.set(
      source,
      withCells(removed, { c1: cell("c1", "restored") }, [C1, C2]),
    );
    expect(store.get(cellAtom("c1"))?.code).toBe("restored");
    expect(store.get(cellAtom("c2"))?.code).toBe("keep this draft");
    expect(store.get(changesAtom)).toEqual([
      {
        kind: "replace_cell",
        base_etag: "c2-etag",
        cell: {
          id: "c2",
          code: "keep this draft",
          name: "_",
          config: cell("c2", "").config,
        },
      },
    ]);
  });

  it("retains edits when the host removes a cell and blocks partial submissions", () => {
    const { store, source, cellAtom, changesAtom, edit } = setup();
    edit((tx) => {
      tx.setCode(C1, "recover this code");
      tx.setCode(C2, "another edit");
    });
    const removed = withCells(document(), { c1: null });
    store.set(source, removed);
    expect(store.get(changesAtom)).toBeNull();
    store.set(source, withCells(removed, { c1: cell("c1", "restored") }));
    expect(store.get(cellAtom("c1"))?.code).toBe("recover this code");
    expect(store.get(changesAtom)).toHaveLength(2);
  });

  it("composes creation, field edits, deletion and order in one publication", () => {
    const { store, cellAtom, orderAtom, edit } = setup();
    const onOrder = vi.fn(() => {
      expect(store.get(cellAtom("c3"))).toEqual({
        id: "c3",
        code: "updated",
        name: "example",
        config: { ...cell("c3", "").config, hide_code: true },
      });
      expect(store.get(cellAtom("c1"))).toBeUndefined();
    });
    const unsubscribeOrder = store.sub(orderAtom, onOrder);
    edit((tx) => {
      tx.createCell({ id: C3, code: "3" }, { after: C2 });
      tx.setCode(C3, "updated");
      tx.setName(C3, "example");
      tx.updateConfig(C3, { hide_code: true });
      tx.deleteCell(C1);
      tx.setOrder([C3, C2]);
      expect(store.get(orderAtom)).toEqual(["c1", "c2"]);
      expect(store.get(cellAtom("c3"))).toBeUndefined();
    });
    expect(store.get(orderAtom)).toEqual(["c3", "c2"]);
    expect(onOrder).toHaveBeenCalledOnce();
    unsubscribeOrder();
  });

  it("does not notify subscribers for edits that change nothing", () => {
    const { store, cellAtom, orderAtom, edit } = setup();
    const onCell = vi.fn();
    const onOrder = vi.fn();
    const unsubscribeCell = store.sub(cellAtom("c1"), onCell);
    const unsubscribeOrder = store.sub(orderAtom, onOrder);
    edit((tx) => {
      tx.setCode(C1, "x = 1");
      tx.updateConfig(C1, { column: null });
    });
    expect(onCell).not.toHaveBeenCalled();
    edit((tx) => tx.setCode(C1, "local"));
    edit((tx) => tx.setCode(C1, "local"));
    edit((tx) => tx.setOrder([C1, C2]));
    expect(onCell).toHaveBeenCalledOnce();
    expect(onOrder).not.toHaveBeenCalled();
    unsubscribeCell();
    unsubscribeOrder();
  });

  it("isolates cell and order subscriptions across local and host updates", () => {
    const initial = document();
    const { store, source, cellAtom, orderAtom, edit } = setup(initial);
    edit((tx) => {
      tx.setCode(C1, "local");
      tx.createCell({ id: C3, code: "new" });
    });
    const c1 = cellAtom("c1");
    const first = store.get(c1);
    const order = store.get(orderAtom);
    const onFirst = vi.fn();
    const onSecond = vi.fn();
    const onOrder = vi.fn();
    const unsubscribe = [
      store.sub(c1, onFirst),
      store.sub(cellAtom("c2"), onSecond),
      store.sub(orderAtom, onOrder),
    ];

    edit((tx) => tx.setCode(C2, "other local"));
    const remote = withCells(initial, {
      c1: cell("c1", "remote", { version: 2, etag: "new-etag" }),
    });
    store.set(source, {
      ...remote,
      revision: {
        ...remote.revision,
        order: [...initial.revision.order],
        app_config: { ...initial.revision.app_config },
      },
    });
    expect(store.get(c1)).toBe(first);
    expect(store.get(orderAtom)).toBe(order);
    expect(onFirst).not.toHaveBeenCalled();
    expect(onSecond).toHaveBeenCalledOnce();
    expect(onOrder).not.toHaveBeenCalled();

    store.set(
      source,
      withCells(remote, {
        c1: cell("c1", "remote", { name: "renamed" }),
      }),
    );
    expect(store.get(cellAtom("c1"))).toEqual({
      id: "c1",
      code: "local",
      name: "renamed",
      config: cell("c1", "").config,
    });
    expect(onFirst).toHaveBeenCalledOnce();
    edit((tx) => tx.setOrder([C3, C2, C1]));
    expect(onOrder).toHaveBeenCalledOnce();
    expect(onFirst).toHaveBeenCalledOnce();
    unsubscribe.forEach((fn) => fn());
  });

  it.each([
    [
      "a missing placement anchor",
      (tx: DocumentEditor) =>
        tx.createCell({ id: C3, code: "" }, { after: cellId("missing") }),
      "Cell missing does not exist",
    ],
    [
      "a deleted placement anchor",
      (tx: DocumentEditor) => {
        tx.deleteCell(C2);
        tx.createCell({ id: C3, code: "" }, { before: C2 });
      },
      "Cell c2 does not exist",
    ],
    [
      "an exception",
      () => {
        throw new Error("failed");
      },
      "failed",
    ],
    [
      "a missing cell",
      (tx: DocumentEditor) => tx.setCode(cellId("missing"), "code"),
      "Cell missing does not exist",
    ],
    [
      "a deleted cell",
      (tx: DocumentEditor) => {
        tx.deleteCell(C2);
        tx.setName(C2, "missing");
      },
      "Cell c2 does not exist",
    ],
    [
      "a duplicate cell",
      (tx: DocumentEditor) => tx.createCell({ id: C1, code: "duplicate" }),
      "Cell c1 already exists",
    ],
    [
      "an incomplete order",
      (tx: DocumentEditor) => tx.setOrder([C1]),
      "Cell order must contain every cell exactly once",
    ],
    [
      "a duplicate in the order",
      (tx: DocumentEditor) => tx.setOrder([C1, C1]),
      "Cell order must contain every cell exactly once",
    ],
    [
      "an unknown cell in the order",
      (tx: DocumentEditor) => tx.setOrder([C1, cellId("missing")]),
      "Cell order must contain every cell exactly once",
    ],
    [
      "an invalid config",
      (tx: DocumentEditor) => tx.updateConfig(C2, { column: 0.5 }),
      "Invalid input",
    ],
  ])("rolls back the whole transaction for %s", (_, fail, message) => {
    const { store, changesAtom, cellAtom, edit } = setup();
    const onChange = vi.fn();
    const unsubscribe = store.sub(cellAtom("c1"), onChange);
    expect(() =>
      edit((tx) => {
        tx.setCode(C1, "not committed");
        fail(tx);
      }),
    ).toThrow(message);
    expect(store.get(changesAtom)).toEqual([]);
    expect(onChange).not.toHaveBeenCalled();
    edit((tx) => tx.setCode(C1, "next transaction"));
    expect(store.get(cellAtom("c1"))?.code).toBe("next transaction");
    unsubscribe();
  });

  it("expires the editor after a transaction", () => {
    const { store, cellAtom, edit } = setup();
    let saved: DocumentEditor | undefined;
    edit((tx) => {
      saved = tx;
      tx.setCode(C1, "committed");
    });
    expect(() => saved?.setCode(C1, "too late")).toThrow("has ended");
    expect(store.get(cellAtom("c1"))?.code).toBe("committed");
  });

  it("rejects asynchronous transactions without publishing before or after await", async () => {
    const { store, changesAtom, edit } = setup();
    expect(() =>
      edit(async (tx) => {
        tx.setCode(C1, "before await");
        await Promise.resolve();
        tx.setCode(C1, "after await");
      }),
    ).toThrow("must be synchronous");
    await Promise.resolve();
    expect(store.get(changesAtom)).toEqual([]);
  });

  it("rejects nested transactions without overwriting drafts", () => {
    const { store, changesAtom, edit } = setup();
    expect(() =>
      edit((tx) => {
        tx.setCode(C1, "outer");
        edit((inner) => inner.setCode(C2, "inner"));
      }),
    ).toThrow("cannot be nested");
    expect(store.get(changesAtom)).toEqual([]);
  });

  it("does not commit against a source replaced during the callback", () => {
    const { store, source, changesAtom, edit } = setup();
    expect(() =>
      edit((tx) => {
        tx.setCode(C1, "old notebook");
        store.set(source, document("n2"));
      }),
    ).toThrow("changed during the transaction");
    expect(store.get(changesAtom)).toEqual([]);
    store.set(source, document());
    expect(store.get(changesAtom)).toEqual([]);
  });
});
