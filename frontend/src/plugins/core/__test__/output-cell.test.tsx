/* Copyright 2026 Marimo. All rights reserved. */
import { act, render, waitFor } from "@testing-library/react";
import { Provider as SlotzProvider, Slot } from "@marimo-team/react-slotz";
import { Provider } from "jotai";
import type { ReactNode } from "react";
import { z } from "zod";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { MockExecutions } from "@/__mocks__/executions";
import { cellId } from "@/__tests__/branded";
import { hasRunAnyCellAtom } from "@/components/editor/cell/useRunCells";
import { userConfigAtom } from "@/core/config/config";
import { parseUserConfig } from "@/core/config/config-schema";
import type { CellId } from "@/core/cells/ids";
import { initialModeAtom } from "@/core/mode";
import {
  activeNotebookFrameAtom,
  activeNotebookReplicaAtom,
} from "@/core/session/active-notebook";
import { store } from "@/core/state/jotai";
import { HostOutputCell } from "../host-output-cell";
import { OutputCellContext, useOutputCell } from "../output-cell";
import { SlotNames, slotsController } from "@/core/slots/slots";
import { initializeSidebarElement } from "../sidebar-element";
import { registerReactComponent } from "../registerReactComponent";
import { resolveTrustedDataFetchUrl } from "../trusted-url";
import { renderHTML } from "../RenderHTML";

const HTML = { mimetype: "text/html", data: "<p>out</p>" };
const restored = (id: string) =>
  MockExecutions.shown(id, HTML, { run_id: null, runtime_id: null });
const live = (id: string) => MockExecutions.shown(id, HTML);
const a = cellId("a");
const b = cellId("b");

const PAYLOAD = '<p>hi</p><iframe srcdoc="<b>x</b>"></iframe>';

function renderOutput(cell: CellId | null, children: ReactNode) {
  return render(
    <Provider store={store}>
      <OutputCellContext value={cell}>{children}</OutputCellContext>
    </Provider>,
  );
}

function setAutoInstantiate(value: boolean) {
  const cleared = parseUserConfig({});
  store.set(userConfigAtom, {
    ...cleared,
    runtime: { ...cleared.runtime, auto_instantiate: value },
  });
}

describe("output HTML of a restored cell", () => {
  it("gives a sidebar plugin the cell of the output that holds it", async () => {
    initializeSidebarElement();
    const Probe = () => {
      const cell = useOutputCell();
      return (
        <span>
          {cell}:{resolveTrustedDataFetchUrl("/sidebar-data", cell)}
        </span>
      );
    };
    registerReactComponent({
      tagName: "marimo-sidebar-cell-probe",
      validator: z.object({}),
      render: () => <Probe />,
    });
    // The sidebar slot sits outside the output, as in the app.
    const view = render(
      <Provider store={store}>
        <SlotzProvider controller={slotsController}>
          <OutputCellContext value={b}>
            {renderHTML({
              html: "<marimo-sidebar><marimo-sidebar-cell-probe></marimo-sidebar-cell-probe></marimo-sidebar>",
              alwaysSanitizeHtml: false,
            })}
          </OutputCellContext>
          <div data-testid="sidebar-slot">
            <Slot name={SlotNames.SIDEBAR} />
          </div>
        </SlotzProvider>
      </Provider>,
    );
    await waitFor(() => {
      const plugin = view
        .getByTestId("sidebar-slot")
        .querySelector("marimo-sidebar-cell-probe");
      expect(plugin?.shadowRoot?.textContent).toContain("b:/sidebar-data");
    });
  });

  beforeEach(() => {
    setAutoInstantiate(false);
    store.set(initialModeAtom, "edit");
    // Cell b ran in this session; cell a still shows its restored output.
    store.set(hasRunAnyCellAtom, true);
    MockExecutions.seed(store, [restored("a"), live("b")]);
  });

  afterEach(() => {
    store.set(hasRunAnyCellAtom, false);
    store.set(activeNotebookReplicaAtom, null);
    store.set(activeNotebookFrameAtom, null);
  });

  it("stays sanitized after another cell runs", () => {
    const { container } = renderOutput(
      a,
      renderHTML({ html: PAYLOAD, alwaysSanitizeHtml: false }),
    );
    expect(container.innerHTML).toBe("<p>hi</p>");
  });

  it("renders in full once its own cell runs", () => {
    const { container } = renderOutput(
      a,
      renderHTML({ html: PAYLOAD, alwaysSanitizeHtml: false }),
    );
    act(() => {
      MockExecutions.seed(store, [restored("a"), live("a"), live("b")]);
    });
    expect(container.querySelector("iframe")).not.toBeNull();
  });

  it("does not change the output of a cell that ran", () => {
    const { container } = renderOutput(
      b,
      renderHTML({ html: PAYLOAD, alwaysSanitizeHtml: false }),
    );
    expect(container.querySelector("iframe")).not.toBeNull();
  });

  it("renders in full when auto_instantiate is on", () => {
    setAutoInstantiate(true);
    const { container } = renderOutput(
      a,
      renderHTML({ html: PAYLOAD, alwaysSanitizeHtml: false }),
    );
    expect(container.querySelector("iframe")).not.toBeNull();
  });

  it("gives marimo elements' own roots the cell of the output", () => {
    const { container } = renderOutput(
      a,
      renderHTML({
        html: "<marimo-probe-a></marimo-probe-a>",
        alwaysSanitizeHtml: false,
      }),
    );
    const element = container.querySelector("marimo-probe-a");
    expect(element).not.toBeNull();

    const Cell = () => <span>{useOutputCell() ?? "unknown"}</span>;
    const { container: root } = render(
      <HostOutputCell host={element as Element}>
        <Cell />
      </HostOutputCell>,
    );
    expect(root.textContent).toBe("a");

    // An element RenderHTML did not create has no cell.
    const { container: other } = render(
      <HostOutputCell host={document.createElement("marimo-probe-b")}>
        <Cell />
      </HostOutputCell>,
    );
    expect(other.textContent).toBe("unknown");
  });
});
