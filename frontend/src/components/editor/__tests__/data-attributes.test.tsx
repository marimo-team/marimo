/* Copyright 2026 Marimo. All rights reserved. */
import { seedEditor } from "@/__mocks__/editor";

import { defaultUserConfig } from "@/core/config/config-schema";
import { render } from "@testing-library/react";
import { createStore } from "jotai";
import { beforeAll, describe, expect, it } from "vitest";
import { SetupMocks } from "@/__mocks__/common";
import { DocumentWrapper, mockDocumentModel } from "@/__mocks__/document";
import { MockNotebook } from "@/__mocks__/notebook";
import { MockRequestClient } from "@/__mocks__/requests";
import { cellId } from "@/__tests__/branded";
import { TooltipProvider } from "@/components/ui/tooltip";

import type { OutputMessage } from "@/core/kernel/messages";
import type { AppMode } from "@/core/mode";
import { requestClientAtom } from "@/core/network/requests";
import { Cell } from "../notebook-cell";
import { OutputArea } from "../Output";

beforeAll(() => {
  SetupMocks.resizeObserver();
  global.HTMLDivElement.prototype.scrollIntoView = () => {
    // do nothing
  };
});

describe("Cell data attributes", () => {
  it.each(["edit", "read", "present"])(
    "should render cell with data-cell-id and data-cell-name in %s mode",
    (mode) => {
      const cid = cellId("test");
      const cellName = "test_cell";
      const store = createStore();
      store.set(requestClientAtom, MockRequestClient.create());
      const model = seedEditor(
        store,
        MockNotebook.notebookState({ cells: { [cid]: { name: cellName } } }),
      );
      const { container } = render(
        <DocumentWrapper store={store} model={model}>
          <TooltipProvider>
            <Cell
              cellId={cid}
              mode={mode as AppMode}
              canDelete={true}
              userConfig={defaultUserConfig()}
              isCollapsed={false}
              collapseCount={0}
              canMoveX={false}
              theme="light"
              showPlaceholder={false}
            />
          </TooltipProvider>
        </DocumentWrapper>,
      );

      const cellElement = container.querySelector(`[data-cell-id="${cid}"]`);
      expect(cellElement).toBeTruthy();
      expect(cellElement?.getAttribute("data-cell-name")).toBe(cellName);
    },
  );
});

describe("Output data attributes", () => {
  it("should render output with data-cell-role", () => {
    const cid = cellId("test");
    const output: OutputMessage = {
      channel: "output",
      mimetype: "text/plain",
      data: "test output",
      timestamp: 0,
    };

    const store = createStore();
    const { model } = mockDocumentModel(store, null);
    const { container } = render(
      <DocumentWrapper store={store} model={model}>
        <TooltipProvider>
          <OutputArea
            output={output}
            cellId={cid}
            stale={false}
            loading={false}
            allowExpand={true}
            className="test-output"
          />
        </TooltipProvider>
      </DocumentWrapper>,
    );

    const outputElement = container.querySelector('[data-cell-role="output"]');
    expect(outputElement).toBeTruthy();
  });
});
