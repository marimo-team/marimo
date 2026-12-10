/* Copyright 2026 Marimo. All rights reserved. */

import { type Atom, createStore } from "jotai";
import { describe, expect, test } from "vitest";
import { cellId } from "@/__tests__/branded";
import { mockDocumentModel } from "@/__mocks__/document";
import {
  cell,
  document as fixture,
  withCells,
} from "@/core/notebook/document/__tests__/fixtures";
import {
  cellErrorsAtom,
  cellHandleAtom,
  documentCellAtom,
  cellIdToNamesMap,
  cellRuntimeAtom,
  needsRunAtom,
  notebookOutline,
} from "@/core/cells/cells";

const options = { time: 500, warmupTime: 200, iterations: 100 };
const code = Array.from({ length: 20 }, (_, i) => `value_${i} = ${i}`).join(
  "\n",
);

for (const count of [10, 25, 100, 1000]) {
  describe(`${count} cells / 20 lines each`, () => {
    for (const mode of [
      "store",
      "cell subscribers",
      "derived subscribers",
    ] as const) {
      describe(`${mode}`, () => {
        const ids = Array.from({ length: count }, (_, i) =>
          cellId(`bench-${i}`),
        );
        const store = createStore();
        const unsubscribes: Array<() => void> = [];
        const target = ids[Math.floor(ids.length / 2)];
        const base = withCells(fixture(), {
          c1: null,
          c2: null,
          ...Object.fromEntries(ids.map((id) => [id, cell(id, code)])),
        });
        const versions = [0, 1].map((version) =>
          withCells(base, { [target]: cell(target, `${code}\n# ${version}`) }),
        );
        let model: ReturnType<typeof mockDocumentModel>;
        let iteration = 0;
        function edit() {
          store.set(model.documentAtom, versions[iteration++ % 2]);
        }
        function setup() {
          iteration = 0;
          model = mockDocumentModel(store, base);
          const subscribe = (value: Atom<unknown>) => {
            unsubscribes.push(store.sub(value, () => undefined));
          };
          if (mode === "cell subscribers" || mode === "derived subscribers") {
            for (const id of ids) {
              subscribe(documentCellAtom(id));
              subscribe(cellRuntimeAtom(id));
              subscribe(cellHandleAtom(id));
            }
          }
          if (mode === "derived subscribers") {
            for (const value of [
              cellErrorsAtom,
              notebookOutline,
              cellIdToNamesMap,
              needsRunAtom,
            ]) {
              subscribe(value);
            }
          }

          // Verify the fixture really edits one cell, preserving unrelated data.
          const other = store.get(documentCellAtom(ids[0]));
          edit();
          expect(store.get(documentCellAtom(target))?.code).toBe(
            `${code}\n# 0`,
          );
          expect(store.get(documentCellAtom(ids[0]))).toBe(other);
        }

        function teardown() {
          for (const unsubscribe of unsubscribes) {
            unsubscribe();
          }
          unsubscribes.length = 0;
          model.stop();
        }

        test("one edit", async ({ bench }) => {
          await bench(
            "one edit",
            { beforeAll: setup, afterAll: teardown },
            edit,
          ).run(options);
        });
      });
    }
  });
}
