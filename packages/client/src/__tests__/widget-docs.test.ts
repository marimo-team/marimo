/* Copyright 2026 Marimo. All rights reserved. */

import { execFileSync } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";
import { expect, it, onTestFinished } from "vitest";
import { SliderState } from "../widgets/index.ts";

it("preserves widget documentation in the declarations that editors read", () => {
  const root = fileURLToPath(new URL("../../", import.meta.url));
  const out = mkdtempSync(join(root, ".widget-docs-"));
  onTestFinished(() => rmSync(out, { recursive: true, force: true }));
  execFileSync(process.execPath, [
    join(root, "node_modules/typescript/bin/tsc"),
    "-p",
    join(root, "tsconfig.build.json"),
    "--emitDeclarationOnly",
    "--outDir",
    out,
  ]);

  const file = join(out, "consumer.ts");
  const source = `
    import type { NotebookClient } from "./index.js";
    import { Slider } from "./widgets/index.js";
    declare const notebook: NotebookClient;
    declare const record: Parameters<NotebookClient["model"]>[0];
    const slider = notebook.model(record, Slider);
    slider.config.steps;
    slider.state.value;
  `;
  const service = ts.createLanguageService({
    ...ts.sys,
    useCaseSensitiveFileNames: () => ts.sys.useCaseSensitiveFileNames,
    getCompilationSettings: () => ({
      module: ts.ModuleKind.NodeNext,
      strict: true,
      skipLibCheck: true,
    }),
    getScriptFileNames: () => [file],
    getScriptVersion: () => "1",
    getDefaultLibFileName: ts.getDefaultLibFilePath,
    getScriptSnapshot(path) {
      const text = path === file ? source : ts.sys.readFile(path);
      return text === undefined
        ? undefined
        : ts.ScriptSnapshot.fromString(text);
    },
  });
  onTestFinished(() => service.dispose());
  function hover(expression: string) {
    const position = source.lastIndexOf(expression) + expression.length - 1;
    const info = service.getQuickInfoAtPosition(file, position);
    return ts.displayPartsToString(info?.documentation);
  }
  expect(hover("slider.config.steps")).toContain("slider order");
  expect(hover("slider.state.value")).toBe(SliderState.shape.value.description);
}, 30_000);
