/* Copyright 2026 Marimo. All rights reserved. */

/**
 * Whether the current environment is in the VSCode extension
 */
export function isInVscodeExtension(): boolean {
  // VS Code adds this attribute to the body before loading webview scripts.
  return document.body?.hasAttribute("data-vscode-theme-kind") ?? false;
}
