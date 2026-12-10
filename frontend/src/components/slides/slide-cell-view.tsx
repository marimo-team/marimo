/* Copyright 2026 Marimo. All rights reserved. */

import { RedactedCode } from "@/components/editor/code/redacted-code";
import { useMemo, useRef, useState } from "react";
import type { EditorView } from "@codemirror/view";
import { useAtomValue } from "jotai";
import useEvent from "react-use-event-hook";
import { cellDomProps } from "@/components/editor/common";
import { CellEditor } from "@/components/editor/cell/code/cell-editor";
import { LanguageToggles } from "@/components/editor/cell/code/language-toggle";
import { CellStatusComponent } from "@/components/editor/cell/CellStatus";
import { RunButton } from "@/components/editor/cell/RunButton";
import { StopButton } from "@/components/editor/cell/StopButton";
import { useRunCell } from "@/components/editor/cell/useRunCells";
import { Slide as CellOutputSlide } from "@/components/slides/slide";
import { maybeAddMarimoImport } from "@/core/cells/add-missing-import";
import { outputIsStale } from "@/core/cells/cell";
import { useCellActions } from "@/core/cells/actions";
import { autoInstantiateAtom, useUserConfig } from "@/core/config/config";
import {
  cellRunReason,
  cellStatusClasses,
  isUninstantiated,
} from "@/core/cells/utils";
import type { RuntimeCell } from "@/core/cells/types";
import type { LanguageAdapterType } from "@/core/codemirror/language/types";
import { useCellPresentation } from "@/core/executions";
import { connectionAtom } from "@/core/network/connection";
import { useTheme } from "@/theme/useTheme";
import { cn } from "@/utils/cn";
import { ReadonlyCode } from "../editor/code/readonly-python-code";
import { getReadonlyCodeDisplay } from "@/core/cells/readonly-code-display";

/**
 * Renders a single cell in the slides view as an editable CodeMirror editor
 * stacked with its output, mirroring the notebook layout. Editing and
 * Ctrl/Cmd+Enter run the cell against the live kernel so presenters can iterate
 * without leaving the slide deck.
 */
export const SlideCellView = ({ cell }: { cell: RuntimeCell }) => {
  const [userConfig] = useUserConfig();
  const { theme } = useTheme();
  const runCell = useRunCell(cell.id);
  const connection = useAtomValue(connectionAtom);
  const { createCell } = useCellActions();
  const autoInstantiate = useAtomValue(autoInstantiateAtom);
  const editorViewRef = useRef<EditorView | null>(null);
  const editorViewParentRef = useRef<HTMLDivElement | null>(null);
  const [languageAdapter, setLanguageAdapter] = useState<
    LanguageAdapterType | undefined
  >();

  const afterToggleLanguage = useEvent(() => {
    maybeAddMarimoImport({
      autoInstantiate,
      createCell,
    });
  });

  // Must be a stable identity: it feeds the editor's `extensions` memo
  const showHiddenCode = useEvent(() => undefined);

  const cellOutputPosition = userConfig.display.cell_output;
  const hasOutput = cell.output != null;
  const { execution, freshness } = useCellPresentation(cell.id);
  const errored = execution.outcome === "failed";
  const interrupted = execution.outcome === "cancelled";
  const stopped = execution.outcome === "skipped";

  const uninstantiated = isUninstantiated(execution);

  const needsRun = cellRunReason(execution, freshness, cell) !== null;

  const editorWrapperClassName = cn(
    "marimo-cell",
    "hover-actions-parent",
    "interactive",
    cellStatusClasses({
      needsRun,
      errored,
      stopped,
      disabled: cell.config.disabled,
      blocked: execution.blocked,
    }),
  );

  const output = (
    <CellOutputSlide
      cellId={cell.id}
      status={execution.status}
      output={cell.output}
      stale={outputIsStale(execution, freshness, false)}
    />
  );

  const toolbar = (
    <div className="absolute top-1 right-2 z-10 flex items-center gap-1.5">
      <CellStatusComponent
        editing={true}
        status={execution.status}
        disabled={cell.config.disabled ?? false}
        freshness={freshness}
        interrupted={interrupted}
        elapsedTime={execution.duration}
        startedAt={execution.startedAt}
        blocked={execution.shownBlock}
        uninstantiated={uninstantiated}
      />
      {cell.code !== null && (
        <LanguageToggles
          code={cell.code}
          editorViewRef={editorViewRef}
          currentLanguageAdapter={languageAdapter}
          onAfterToggleSQL={afterToggleLanguage}
          onAfterToggleMarkdown={afterToggleLanguage}
          className="flex items-center gap-1"
        />
      )}
      <div className="flex items-center shadow-none gap-1">
        <RunButton
          edited={freshness.sourceChanged}
          status={execution.status}
          blocked={execution.blocked}
          needsRun={needsRun}
          connectionState={connection.state}
          config={cell.config}
          onClick={runCell}
        />
        <StopButton
          status={execution.status}
          connectionState={connection.state}
        />
      </div>
    </div>
  );

  const editor = (
    <div
      tabIndex={-1}
      className={editorWrapperClassName}
      {...cellDomProps(cell.id, cell.name)}
    >
      <CellEditor
        theme={theme}
        showPlaceholder={false}
        id={cell.id}
        code={cell.code}
        config={cell.config}
        status={execution.status}
        runCell={runCell}
        setEditorView={(ev) => {
          editorViewRef.current = ev;
        }}
        userConfig={userConfig}
        editorViewRef={editorViewRef}
        editorViewParentRef={editorViewParentRef}
        hasOutput={hasOutput}
        // hide_code is intentionally overridden in the slide view; the editor
        // is unmounted entirely when the user toggles code off.
        showHiddenCode={showHiddenCode}
        languageAdapter={languageAdapter}
        setLanguageAdapter={setLanguageAdapter}
        showLanguageToggles={false}
        // The reveal.js transforms in slides view break the inline AI
        // tooltip's fixed positioning, so disable it here.
        inlineAiTooltip={false}
        outputArea={cellOutputPosition}
        // Parent tooltips (completions, hover, signature help) to the Reveal
        // viewport so they stay visible when presenting fullscreen; `#App` sits
        // outside the fullscreened subtree and would never paint.
        tooltipParentSelector=".reveal-viewport"
      />
      {toolbar}
    </div>
  );

  return (
    <>
      {cellOutputPosition === "above" && output}
      {editor}
      {cellOutputPosition === "below" && output}
    </>
  );
};

export const SlideCellReadOnlyView = ({ cell }: { cell: RuntimeCell }) => {
  const [userConfig] = useUserConfig();
  const cellOutputPosition = userConfig.display.cell_output;
  const { execution, freshness } = useCellPresentation(cell.id);

  const display = useMemo(
    () => (cell.code === null ? null : getReadonlyCodeDisplay(cell.code)),
    [cell.code],
  );

  const output = (
    <CellOutputSlide
      cellId={cell.id}
      status={execution.status}
      output={cell.output}
      stale={outputIsStale(execution, freshness, false)}
    />
  );

  const editor = (
    <div className="marimo-cell" {...cellDomProps(cell.id, cell.name)}>
      {display ? (
        <ReadonlyCode
          code={display.code}
          language={display.language}
          showHideCode={false}
        />
      ) : (
        <RedactedCode />
      )}
    </div>
  );

  return (
    <>
      {cellOutputPosition === "above" && output}
      {editor}
      {cellOutputPosition === "below" && output}
    </>
  );
};
