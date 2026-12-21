/* Copyright 2026 Marimo. All rights reserved. */
import { EditorView } from "@codemirror/view";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cellId } from "@/__tests__/branded";
import { initialNotebookState, notebookAtom } from "@/core/cells/cells";
import { createCell } from "@/core/cells/types";
import { store } from "@/core/state/jotai";
import { CopilotDocument } from "../document";
import * as notebookCodes from "../getCodes";

describe("CopilotDocument", () => {
  afterEach(() => {
    store.set(notebookAtom, initialNotebookState());
    vi.restoreAllMocks();
  });

  it("keeps imports in notebook order and updates the prefix on cell switch, reorder, and deletion", () => {
    const first = cellId("first");
    const second = cellId("second");
    const duplicate = cellId("duplicate");
    const empty = cellId("empty");
    const math = cellId("math");
    const random = cellId("random");
    store.set(notebookAtom, {
      ...initialNotebookState(),
      cellIds: [first, second, duplicate, empty, math, random],
      cellData: {
        [first]: createCell({ id: first, code: "first = 1" }),
        [second]: createCell({ id: second, code: "second = 2" }),
        [duplicate]: createCell({ id: duplicate, code: "first = 1" }),
        [empty]: createCell({ id: empty, code: "" }),
        [math]: createCell({ id: math, code: "import math" }),
        [random]: createCell({ id: random, code: "import random" }),
      },
    });
    const document = new CopilotDocument();
    expect(document.assemble("first = 1")).toBe(
      "import math\nimport random\nsecond = 2\nfirst = 1",
    );
    expect(document.assemble("second = 2")).toBe(
      "import math\nimport random\nfirst = 1\nfirst = 1\nsecond = 2",
    );
    store.set(notebookAtom, (notebook) => ({
      ...notebook,
      cellIds: [second, first, duplicate, empty, random, math],
    }));
    expect(document.assemble("second = 2")).toBe(
      "import random\nimport math\nfirst = 1\nfirst = 1\nsecond = 2",
    );
    store.set(notebookAtom, (notebook) => ({
      ...notebook,
      cellIds: [second, first, empty, math],
    }));
    expect(document.assemble("second = 2")).toBe(
      "import math\nfirst = 1\nsecond = 2",
    );
  });

  it("reuses the prefix across active edits until a mounted upstream cell changes", () => {
    const activeId = cellId("active");
    const upstreamId = cellId("upstream");
    const active = new EditorView({ doc: "pri" });
    const upstream = new EditorView({ doc: "import math" });
    try {
      store.set(notebookAtom, {
        ...initialNotebookState(),
        cellIds: [activeId, upstreamId],
        cellData: {
          [activeId]: createCell({ id: activeId, code: "pri" }),
          [upstreamId]: createCell({ id: upstreamId, code: "import math" }),
        },
        cellHandles: {
          [activeId]: { current: { editorView: active } },
          [upstreamId]: { current: { editorView: upstream } },
        },
      });
      const document = new CopilotDocument();
      const sort = vi.spyOn(notebookCodes, "sortImportsFirst");
      const readUpstream = vi.spyOn(upstream.state.doc, "toString");

      expect(document.assemble("pri")).toBe("import math\npri");
      active.dispatch({ changes: { from: 3, insert: "nt" } });
      expect(document.assemble("print")).toBe("import math\nprint");
      expect(document.assemble("print")).toBe("import math\nprint");
      expect(readUpstream).toHaveBeenCalledTimes(1);
      expect(sort).toHaveBeenCalledTimes(1);

      upstream.dispatch({ changes: { from: 7, to: 11, insert: "random" } });
      expect(document.assemble("print")).toBe("import random\nprint");
      expect(sort).toHaveBeenCalledTimes(2);
    } finally {
      active.destroy();
      upstream.destroy();
    }
  });
});
