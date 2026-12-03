/* Copyright 2026 Marimo. All rights reserved. */

import { Compartment } from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import { act, fireEvent, within } from "@testing-library/react";
import type { createRoot, Root } from "react-dom/client";
import { describe, expect, it, onTestFinished, vi } from "vitest";
import { DATA_FOR_CELL_ID } from "@/components/data-table/cell-utils";
import { CellId } from "@/core/cells/ids";
import { cellIdState } from "@/core/codemirror/cells/state";
import { cellConfigExtension } from "@/core/codemirror/config/extension";
import { defaultUserConfig } from "@/core/config/config-schema";
import { OverridingHotkeyProvider } from "@/core/hotkeys/hotkeys";
import { adaptiveLanguageConfiguration, switchLanguage } from "../extension";
import { languageMetadataField, updateLanguageMetadata } from "../metadata";

const trackRoot = vi.hoisted(() => vi.fn<(root: Root) => void>());

vi.mock("react-dom/client", async (importOriginal) => {
  const original = await importOriginal<typeof import("react-dom/client")>();
  return {
    ...original,
    createRoot: (...args: Parameters<typeof createRoot>) => {
      const root = original.createRoot(...args);
      vi.spyOn(root, "render");
      vi.spyOn(root, "unmount");
      trackRoot(root);
      return root;
    },
  };
});

vi.mock("@/components/editor/connections/components", () => ({
  useAddDetectedDataSource: () => vi.fn(),
}));

const config = defaultUserConfig();
const options = {
  cellId: CellId.create(),
  completionConfig: config.completion,
  lspConfig: config.language_servers,
  diagnosticsConfig: config.diagnostics,
  hotkeys: new OverridingHotkeyProvider({}),
  placeholderType: "marimo-import" as const,
};

const cellId = new Compartment();

async function mountPanel(language: "markdown" | "sql") {
  const view = new EditorView({
    parent: document.body,
    doc:
      language === "markdown" ? 'mo.md(r"hello")' : 'df = mo.sql("select 1")',
    extensions: [
      cellConfigExtension(options),
      cellId.of(cellIdState.of(options.cellId)),
      adaptiveLanguageConfiguration(options),
    ],
  });
  onTestFinished(() => act(() => view.destroy()));
  await act(() => switchLanguage(view, { language }));
  const [root] = trackRoot.mock.calls[0];
  return { view, root, panel: within(view.dom) };
}

describe("language panel renders", () => {
  it.each(["markdown", "sql"] as const)(
    "renders %s once across selection and document edits",
    async (language) => {
      const { view, root } = await mountPanel(language);
      expect(root.render).toHaveBeenCalledTimes(1);

      await act(() => {
        view.dispatch({ selection: { anchor: 1 } });
        view.dispatch({ changes: { from: 0, insert: "x" } });
      });

      expect(trackRoot).toHaveBeenCalledTimes(1);
      expect(root.render).toHaveBeenCalledTimes(1);
    },
  );

  it("updates the Markdown prefix when the checkbox changes", async () => {
    const { view, panel } = await mountPanel("markdown");
    const checkbox = panel.getByRole("checkbox", { name: "Toggle f-string" });
    expect(checkbox).not.toBeChecked();
    fireEvent.click(checkbox);
    expect(view.state.field(languageMetadataField).quotePrefix).toContain("f");
    expect(checkbox).toBeChecked();
  });

  it("defaults a missing Markdown prefix to raw", async () => {
    const { view, panel } = await mountPanel("markdown");
    await act(() =>
      view.dispatch({
        effects: updateLanguageMetadata.of({ quotePrefix: undefined }),
      }),
    );
    expect(view.state.field(languageMetadataField).quotePrefix).toBe("r");
    expect(
      panel.getByRole("checkbox", { name: "Toggle raw string" }),
    ).toBeChecked();
  });

  it("updates the SQL hide-output control when metadata changes", async () => {
    const { view, panel } = await mountPanel("sql");
    const output = panel.getByRole("checkbox", { name: "Hide output" });
    expect(output).not.toBeChecked();
    await act(() =>
      view.dispatch({
        effects: updateLanguageMetadata.of({ showOutput: false }),
      }),
    );
    expect(output).toBeChecked();
  });

  it("updates the SQL engine selector when only the cell ID changes", async () => {
    const { view, panel } = await mountPanel("sql");
    const selector = panel.getByRole("combobox");
    expect(selector).toHaveAttribute(DATA_FOR_CELL_ID, options.cellId);
    const nextId = CellId.create();
    await act(() =>
      view.dispatch({
        effects: cellId.reconfigure(cellIdState.of(nextId)),
      }),
    );
    expect(selector).toHaveAttribute(DATA_FOR_CELL_ID, nextId);
  });

  it("replaces the SQL panel for Markdown and removes it for Python", async () => {
    const { view, root, panel } = await mountPanel("sql");
    await act(() => switchLanguage(view, { language: "markdown" }));
    expect(root.unmount).toHaveBeenCalledTimes(1);
    expect(trackRoot).toHaveBeenCalledTimes(2);
    expect(
      panel.getByRole("checkbox", { name: "Toggle f-string" }),
    ).toBeInTheDocument();

    const [markdownRoot] = trackRoot.mock.calls[1];
    await act(() => switchLanguage(view, { language: "python" }));
    expect(markdownRoot.unmount).toHaveBeenCalledTimes(1);
    expect(view.dom.querySelector(".cm-panel")).toBeNull();
  });
});
