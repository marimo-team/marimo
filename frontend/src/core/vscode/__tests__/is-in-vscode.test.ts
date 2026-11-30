/* Copyright 2026 Marimo. All rights reserved. */
import { afterEach, describe, expect, it, vi } from "vitest";
import { isInVscodeExtension } from "../is-in-vscode";

afterEach(() => {
  document.body.removeAttribute("data-vscode-theme-kind");
  vi.restoreAllMocks();
});

describe("isInVscodeExtension", () => {
  it("detects an ordinary browser", () => {
    expect(isInVscodeExtension()).toBe(false);
  });

  it.each([
    "vscode-light",
    "vscode-dark",
    "vscode-high-contrast",
    "vscode-high-contrast-light",
  ])("detects %s on the first call", (theme) => {
    document.body.setAttribute("data-vscode-theme-kind", theme);
    expect(isInVscodeExtension()).toBe(true);
  });

  it("observes attribute changes without scanning the document", () => {
    const query = vi.spyOn(document, "querySelector");
    const queryAll = vi.spyOn(document, "querySelectorAll");
    expect(isInVscodeExtension()).toBe(false);
    document.body.setAttribute("data-vscode-theme-kind", "vscode-dark");
    for (let i = 0; i < 25; i++) {
      expect(isInVscodeExtension()).toBe(true);
    }
    document.body.removeAttribute("data-vscode-theme-kind");
    expect(isInVscodeExtension()).toBe(false);
    expect(query).not.toHaveBeenCalled();
    expect(queryAll).not.toHaveBeenCalled();
  });
});
