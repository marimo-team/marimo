/* Copyright 2026 Marimo. All rights reserved. */

import {
  copyLineDown,
  copyLineUp,
  defaultKeymap as originalDefaultKeymap,
} from "@codemirror/commands";
import { python } from "@codemirror/lang-python";
import { EditorSelection, EditorState } from "@codemirror/state";
import { EditorView, hoverTooltip } from "@codemirror/view";
import { describe, expect, it, onTestFinished } from "vitest";
import {
  HotkeyProvider,
  OverridingHotkeyProvider,
} from "@/core/hotkeys/hotkeys";
import {
  expandSelection,
  keymapBundle,
  shrinkSelection,
  visibleForTesting,
} from "../keymaps";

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

describe("expand/shrink selection", () => {
  it("expands outward through brackets and shrinks back", () => {
    const view = new EditorView({
      doc: "f(g(x), y)",
      selection: { anchor: 4 },
      extensions: [python()],
    });
    onTestFinished(() => view.destroy());
    const sel = () => {
      const { from, to } = view.state.selection.main;
      return view.state.sliceDoc(from, to);
    };

    expandSelection(view);
    expect(sel()).toBe("x");
    expandSelection(view);
    expect(sel()).toBe("(x)");
    expandSelection(view);
    expect(sel()).toBe("g(x)");
    expandSelection(view);
    expect(sel()).toBe("g(x), y");
    expandSelection(view);
    expect(sel()).toBe("(g(x), y)");

    shrinkSelection(view);
    expect(sel()).toBe("g(x), y");
    shrinkSelection(view);
    shrinkSelection(view);
    shrinkSelection(view);
    shrinkSelection(view);
    expect(view.state.selection.main.head).toBe(4);
    expect(shrinkSelection(view)).toBe(false);

    // Moving the cursor manually forgets the history
    expandSelection(view);
    view.dispatch({ selection: { anchor: 0 } });
    expect(shrinkSelection(view)).toBe(false);
  });

  // Each case: doc, cursor marker (first occurrence), expected selections
  const chains: [string, string, string[]][] = [
    [
      'def hello(who="world"): pass',
      "who",
      ["who", 'who="world"', '(who="world")', 'def hello(who="world"): pass'],
    ],
    [
      "f(g(x), y)",
      "x",
      ["x", "(x)", "g(x)", "g(x), y", "(g(x), y)", "f(g(x), y)"],
    ],
    ["f()", ")", [")", "()", "f()"]],
    ["a[1:n]", "1", ["1", "1:n", "[1:n]", "a[1:n]"]],
    ["a[b[0]:]", "0", ["0", "[0]", "b[0]", "b[0]:", "[b[0]:]", "a[b[0]:]"]],
    [
      '{"k": [1, 2]}',
      "2",
      ["2", "1, 2", "[1, 2]", '"k": [1, 2]', '{"k": [1, 2]}'],
    ],
    ["[x for x in y]", "y", ["y", "x for x in y", "[x for x in y]"]],
    ['f("ab", x)', "b", ['"ab"', '"ab", x', '("ab", x)', 'f("ab", x)']],
    ["f('ab', x)", "b", ["'ab'", "'ab', x", "('ab', x)", "f('ab', x)"]],
    ['f"a{b}c"', "b", ["b", "{b}", 'f"a{b}c"']],
    // Unclosed brackets end in an error node, so they add no steps.
    ["f(x, y", "x", ["x", "(x, y", "f(x, y"]],
  ];

  it.each(chains)("%s from %s", (doc, marker, expected) => {
    const view = new EditorView({
      doc,
      selection: { anchor: doc.indexOf(marker) },
      extensions: [python()],
    });
    onTestFinished(() => view.destroy());
    const sel = () => {
      const { from, to } = view.state.selection.main;
      return view.state.sliceDoc(from, to);
    };

    const seen: string[] = [];
    while (expandSelection(view)) {
      seen.push(sel());
    }
    expect(seen).toEqual(expected);

    const back: string[] = [];
    while (shrinkSelection(view)) {
      back.push(sel());
    }
    expect(back).toEqual([...expected.slice(0, -1).toReversed(), ""]);
  });

  it("expands each cursor independently", () => {
    const view = new EditorView({
      doc: "f(a, b) + g(c)",
      selection: EditorSelection.create([
        EditorSelection.cursor(2),
        EditorSelection.cursor(12),
      ]),
      extensions: [python(), EditorState.allowMultipleSelections.of(true)],
    });
    onTestFinished(() => view.destroy());
    const sels = () =>
      view.state.selection.ranges.map((r) => view.state.sliceDoc(r.from, r.to));

    expandSelection(view);
    expect(sels()).toEqual(["a", "c"]);
    expandSelection(view);
    expect(sels()).toEqual(["a, b", "(c)"]);
  });

  // Known gap: lezer-python has no node for a string's quotes,
  // so its contents are skipped.
  it.fails.each([
    ['f("ab", x)', "b", ["ab", '"ab"', '"ab", x', '("ab", x)', 'f("ab", x)']],
  ] as const)("gap: %s from %s", (doc, marker, expected) => {
    const view = new EditorView({
      doc,
      selection: { anchor: doc.indexOf(marker) },
      extensions: [python()],
    });
    onTestFinished(() => view.destroy());
    const seen: string[] = [];
    while (expandSelection(view)) {
      const { from, to } = view.state.selection.main;
      seen.push(view.state.sliceDoc(from, to));
    }
    expect(seen).toEqual(expected);
  });
});
