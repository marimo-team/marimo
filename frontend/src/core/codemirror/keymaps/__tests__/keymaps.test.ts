/* Copyright 2026 Marimo. All rights reserved. */

import {
  copyLineDown,
  copyLineUp,
  defaultKeymap as originalDefaultKeymap,
} from "@codemirror/commands";
import { python } from "@codemirror/lang-python";
import { EditorView, hoverTooltip } from "@codemirror/view";
import { describe, expect, it, onTestFinished } from "vitest";
import {
  HotkeyProvider,
  OverridingHotkeyProvider,
} from "@/core/hotkeys/hotkeys";
import { keymapBundle, visibleForTesting } from "../keymaps";

const { defaultKeymap, defaultVimKeymap, overrideKeymap, OVERRIDDEN_COMMANDS } =
  visibleForTesting;

async function setupVimHover() {
  const hover = hoverTooltip((_view, pos) => ({
    pos,
    create: () => ({ dom: document.createElement("div") }),
  }));
  const view = new EditorView({
    doc: "print()",
    selection: { anchor: 2 },
    extensions: [
      keymapBundle({ preset: "vim", overrides: {} }, HotkeyProvider.create()),
      hover,
    ],
    parent: document.body,
  });
  onTestFinished(() => view.destroy());
  await new Promise(requestAnimationFrame);

  const press = (key: string) => {
    const event = new KeyboardEvent("keydown", {
      key,
      shiftKey: key === "K",
      bubbles: true,
      cancelable: true,
    });
    view.contentDOM.dispatchEvent(event);
    return event;
  };

  return { press, activeHover: () => view.state.field(hover.active) };
}

describe("keymaps", () => {
  it("should filter out overridden commands from default keymap", () => {
    // Get the defaultKeymap function result
    const filteredKeymap = defaultKeymap();

    // Original keymap should have more entries than the filtered one
    expect(originalDefaultKeymap.length).toBeGreaterThan(filteredKeymap.length);

    // The difference should be equal to the size of OVERRIDDEN_COMMANDS
    expect(originalDefaultKeymap.length - filteredKeymap.length).toBe(
      OVERRIDDEN_COMMANDS.size,
    );

    // Verify none of the overridden commands are in the filtered keymap
    for (const binding of filteredKeymap) {
      expect(OVERRIDDEN_COMMANDS.has(binding.run)).toBe(false);
    }
  });

  it("defaultVimKeymap should remove conflicting keys", () => {
    const vimKeymap = defaultVimKeymap();
    expect(vimKeymap.length).toBeLessThan(defaultKeymap().length);
  });

  it("opens hover with K and closes it with Escape in Vim Normal mode", async () => {
    const { press, activeHover } = await setupVimHover();

    press("K");
    expect(activeHover()[0]?.pos).toBe(2);
    press("Escape");
    expect(activeHover()).toEqual([]);
  });

  it("does not intercept K or show hover in Vim Insert mode", async () => {
    const { press, activeHover } = await setupVimHover();

    press("i");
    expect(press("K").defaultPrevented).toBe(false);
    expect(activeHover()).toEqual([]);
  });

  it("expands into Vim visual mode, so d deletes the bracket contents", async () => {
    const view = new EditorView({
      doc: "f(a, b)",
      selection: { anchor: 2 },
      extensions: [
        python(),
        keymapBundle({ preset: "vim", overrides: {} }, HotkeyProvider.create()),
      ],
      parent: document.body,
    });
    onTestFinished(() => view.destroy());
    await new Promise(requestAnimationFrame);
    const press = (init: KeyboardEventInit) =>
      view.contentDOM.dispatchEvent(
        new KeyboardEvent("keydown", { bubbles: true, ...init }),
      );

    press({ key: "ArrowRight", altKey: true, shiftKey: true });
    press({ key: "ArrowRight", altKey: true, shiftKey: true });
    press({ key: "d" });
    expect(view.state.doc.toString()).toBe("f()");
  });

  describe("expand/shrink selection keys at their boundaries", () => {
    // jsdom is neither mac nor windows, so these are the Linux keys, which
    // CodeMirror also binds to selectSyntaxLeft/Right.
    const rangeOf = (view: EditorView) =>
      [view.state.selection.main.from, view.state.selection.main.to] as const;
    function setupSelectionKeys(doc: string, anchor: number) {
      const view = new EditorView({
        doc,
        selection: { anchor },
        extensions: [
          python(),
          keymapBundle(
            { preset: "default", overrides: {} },
            HotkeyProvider.create(),
          ),
        ],
        parent: document.body,
      });
      onTestFinished(() => view.destroy());
      const press = (key: "ArrowLeft" | "ArrowRight") => {
        const event = new KeyboardEvent("keydown", {
          key,
          altKey: true,
          shiftKey: true,
          bubbles: true,
          cancelable: true,
        });
        view.contentDOM.dispatchEvent(event);
        return event;
      };
      const selected = () => view.state.sliceDoc(...rangeOf(view));
      return { view, press, selected };
    }

    it("shrink with no history leaves the selection alone", () => {
      const { view, press } = setupSelectionKeys("f(a, b) + c", 2);

      expect(press("ArrowLeft").defaultPrevented).toBe(true);
      expect(rangeOf(view)).toEqual([2, 2]);
    });

    it("expand at the outermost node leaves the selection and history alone", () => {
      const doc = "b = f(x)\na = 1";
      const { view, press, selected } = setupSelectionKeys(doc, 6);
      const chain = ["x", "(x)", "f(x)", "b = f(x)"];

      for (const expected of chain) {
        press("ArrowRight");
        expect(selected()).toBe(expected);
      }
      expect(press("ArrowRight").defaultPrevented).toBe(true);
      expect(selected()).toBe("b = f(x)");

      for (const expected of [...chain.slice(0, -1).toReversed(), ""]) {
        press("ArrowLeft");
        expect(selected()).toBe(expected);
      }
      expect(rangeOf(view)).toEqual([6, 6]);
    });
  });

  it("overrideKeymap should have the same size as OVERRIDDEN_COMMANDS", () => {
    const keys = overrideKeymap(HotkeyProvider.create());
    expect(keys.length).toBe(OVERRIDDEN_COMMANDS.size);

    for (const command of OVERRIDDEN_COMMANDS) {
      expect(keys.some((k) => k.run === command)).toBe(true);
    }
  });

  it.each([
    ["cell.copyLineUp", copyLineUp, "Alt-Shift-ArrowUp"],
    ["cell.copyLineDown", copyLineDown, "Alt-Shift-ArrowDown"],
  ] as const)(
    "%s is bound to the configured hotkey, not CodeMirror's default",
    (action, command, defaultKey) => {
      // Without an override, the binding matches CodeMirror's default key.
      expect(
        overrideKeymap(HotkeyProvider.create()).find((k) => k.run === command)
          ?.key,
      ).toBe(defaultKey);

      // With an override, the binding follows the user's configured key.
      // This is what `editable: true` on these hotkeys promises.
      expect(
        overrideKeymap(
          new OverridingHotkeyProvider({ [action]: "Ctrl-d" }),
        ).find((k) => k.run === command)?.key,
      ).toBe("Ctrl-d");
    },
  );
});
