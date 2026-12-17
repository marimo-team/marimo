/* Copyright 2026 Marimo. All rights reserved. */

import { defaultUserConfig } from "@/core/config/config-schema";

import { EditorState, type Extension } from "@codemirror/state";
import { EditorView, keymap } from "@codemirror/view";
import { showAiEditInput } from "@marimo-team/codemirror-ai";
import { afterEach, describe, expect, test, vi } from "vitest";
import { cellId } from "@/__tests__/branded";
import { configOverridesAtom } from "@/core/config/config";
import type { ExperimentalFeatures } from "@/core/config/feature-flag";
import { OverridingHotkeyProvider } from "@/core/hotkeys/hotkeys";
import { connectionAtom } from "@/core/network/connection";
import { ConnectionState } from "@/core/session/types";
import { store } from "@/core/state/jotai";
import { invariant } from "@/utils/invariant";
import { Objects } from "@/utils/objects";
import type { CodemirrorCellActions } from "../cells/state";
import { type CodeMirrorSetupOpts, setupCodeMirror } from "../cm";
import { PythonLanguageAdapter } from "../language/languages/python";

vi.mock("@/core/config/config", async (importOriginal) => {
  const original = await importOriginal<{}>();
  return {
    ...original,
    parseAppConfig: () => ({}),
    parseUserConfig: () => ({}),
  };
});
vi.mock("@/core/config/config", async (importOriginal) => {
  const original = await importOriginal<{}>();
  return {
    ...original,
    parseAppConfig: () => ({}),
    parseUserConfig: () => ({}),
  };
});

function namedFunction(name: string) {
  const fn = () => false;
  Object.defineProperty(fn, "name", { value: name });
  return fn;
}

function getOpts() {
  return {
    cellId: cellId("0"),
    showPlaceholder: false,
    enableAI: false,
    cellActions: {
      toggleHideCode: namedFunction("toggleHideCode"),
      askAiAboutCell: namedFunction("askAiAboutCell"),
      aiCellCompletion: namedFunction("aiCellCompletion"),
      createManyBelow: namedFunction("createManyBelow"),
      onRun: namedFunction("onRun"),
      deleteCell: namedFunction("deleteCell"),
      afterToggleMarkdown: namedFunction("afterToggleMarkdown"),
      afterToggleSQL: namedFunction("afterToggleSQL"),
    } as unknown as CodemirrorCellActions,
    completionConfig: {
      ...defaultUserConfig().completion,
      activate_on_typing: false,
      signature_hint_on_typing: false,
      copilot: false,
    },
    keymapConfig: {
      preset: "default",
      overrides: {},
    },
    lspConfig: {
      pylsp: {
        ...defaultUserConfig().language_servers.pylsp,
        enabled: false,
      },
      diagnostics: { ...defaultUserConfig().diagnostics, enabled: false },
    },
    diagnosticsConfig: { ...defaultUserConfig().diagnostics },
    hotkeys: new OverridingHotkeyProvider({}),
    theme: "light",
    displayConfig: { reference_highlighting: false, code_lens: true },
    inlineAiTooltip: false,
  } as const;
}

function setup(config: Partial<CodeMirrorSetupOpts> = {}): Extension[] {
  return setupCodeMirror({ ...getOpts(), ...config });
}

function prettyPrintKeymaps(state: EditorState) {
  const keymaps = state.facet(keymap).flat();
  const prettyKeymaps = keymaps.map((keymap) => {
    const { key, run, any, shift, ...rest } = keymap;
    return {
      key: key?.toString(),
      ...(any ? { any: any.name || "<no name>" } : {}),
      ...(run ? { run: run.name || "<no name>" } : {}),
      ...(shift ? { shift: shift.name || "<no name>" } : {}),
      ...rest,
    };
  });
  return prettyKeymaps;
}

function getDuplicateKeymaps(state: EditorState) {
  const prettyKeymaps = prettyPrintKeymaps(state);
  const groupBy = Objects.groupBy(
    prettyKeymaps,
    (keymap) => keymap.key,
    (keymap) => keymap,
  );
  const duplicates = Objects.fromEntries(
    Object.entries(groupBy).filter(([_key, value]) => value.length > 1),
  );
  return duplicates;
}

describe("snapshot all duplicate keymaps", () => {
  // This test just ensures we are not accidentally overlapping keymaps
  // without handling it (precedence or otherwise).

  test("default keymaps", () => {
    const extensions = setup();
    const duplicates = getDuplicateKeymaps(
      EditorState.create({ extensions: extensions }),
    );
    // Total duplicates:
    // if this changes, please make sure to validate they are not conflicting
    expect(Object.values(duplicates).flat().length).toMatchInlineSnapshot("18");
    expect(duplicates).toMatchSnapshot();
  });

  test("vim keymaps", () => {
    const extensions = setup({
      keymapConfig: { preset: "vim", overrides: {} },
    });
    const duplicates = getDuplicateKeymaps(
      EditorState.create({ extensions: extensions }),
    );
    // Total duplicates:
    // if this changes, please make sure to validate they are not conflicting
    expect(Object.values(duplicates).flat().length).toMatchInlineSnapshot("18");
    expect(duplicates).toMatchSnapshot();
  });
});

test("auto_close_pairs: false removes closeBrackets keymaps", () => {
  const withAutoClose = EditorState.create({
    extensions: setup(),
  });
  const withoutAutoClose = EditorState.create({
    extensions: setup({
      completionConfig: {
        ...getOpts().completionConfig,
        auto_close_pairs: false,
      },
    }),
  });

  const keysWith = withAutoClose.facet(keymap).flat();
  const keysWithout = withoutAutoClose.facet(keymap).flat();

  // closeBracketsKeymap contributes Backspace and Enter handlers
  expect(keysWith.length).toBeGreaterThan(keysWithout.length);

  const hasBracketPairHandler = (state: EditorState) =>
    state
      .facet(keymap)
      .flat()
      .some((k) => k.run?.name === "deleteBracketPair");

  expect(hasBracketPairHandler(withAutoClose)).toBe(true);
  expect(hasBracketPairHandler(withoutAutoClose)).toBe(false);
});

test("go to definition falls through to lower-priority LSP keymap", () => {
  const lspGoToDefinition = vi.fn(() => true);
  const goToDefinitionKey = getOpts().hotkeys.getHotkey(
    "cell.goToDefinition",
  ).key;

  const view = new EditorView({
    state: EditorState.create({
      doc: "parser.add_argument('--foo')",
      selection: { anchor: "parser.".length },
      extensions: [
        ...setup(),
        keymap.of([{ key: goToDefinitionKey, run: lspGoToDefinition }]),
      ],
    }),
    parent: document.body,
  });

  try {
    const event = new KeyboardEvent("keydown", {
      key: goToDefinitionKey,
      bubbles: true,
      cancelable: true,
    });
    view.contentDOM.dispatchEvent(event);

    expect(lspGoToDefinition).toHaveBeenCalledOnce();
  } finally {
    view.destroy();
  }
});

test("placeholder adds another extension", () => {
  const opts = getOpts();
  const withAI = new PythonLanguageAdapter()
    .getExtension({
      cellId: opts.cellId,
      completionConfig: opts.completionConfig,
      hotkeys: opts.hotkeys,
      placeholderType: "marimo-import",
      lspConfig: opts.lspConfig,
    })
    .flat();
  const withoutAI = new PythonLanguageAdapter()
    .getExtension({
      cellId: opts.cellId,
      completionConfig: opts.completionConfig,
      hotkeys: opts.hotkeys,
      placeholderType: "none",
      lspConfig: opts.lspConfig,
    })
    .flat();
  expect(withAI.length - 1).toBe(withoutAI.length);
});

test("ai adds more extensions", () => {
  const opts = getOpts();
  const withAI = new PythonLanguageAdapter()
    .getExtension({
      cellId: opts.cellId,
      completionConfig: opts.completionConfig,
      hotkeys: opts.hotkeys,
      placeholderType: "ai",
      lspConfig: opts.lspConfig,
    })
    .flat();
  const withoutAI = new PythonLanguageAdapter()
    .getExtension({
      cellId: opts.cellId,
      completionConfig: opts.completionConfig,
      hotkeys: opts.hotkeys,
      placeholderType: "none",
      lspConfig: opts.lspConfig,
    })
    .flat();
  expect(withAI.length - 2).toBe(withoutAI.length);
});

test("empty-cell AI action opens chat without invoking the local refactor prompt", () => {
  const askAiAboutCell = vi.fn();
  const aiCellCompletion = vi.fn();
  const view = new EditorView({
    state: EditorState.create({
      doc: "",
      extensions: setup({
        showPlaceholder: true,
        enableAI: false,
        enableAIChat: true,
        cellActions: {
          ...getOpts().cellActions,
          askAiAboutCell,
          aiCellCompletion,
        },
      }),
    }),
  });
  try {
    const button = view.dom.querySelector<HTMLButtonElement>(
      ".cm-clickable-placeholder",
    );
    expect(button?.textContent).toBe("generate with AI");
    button?.click();
    expect(askAiAboutCell).toHaveBeenCalledOnce();
    expect(aiCellCompletion).not.toHaveBeenCalled();
  } finally {
    view.destroy();
  }
});

describe("editor styles are shared between cells", () => {
  afterEach(() => {
    store.set(configOverridesAtom, {});
  });

  test.each([
    ["default", {}, {}],
    ["clickable placeholder", { enableAIChat: true }, {}],
    ["debugger", {}, { debugger: true }],
    ["line timing", {}, { line_timing: true }],
  ] satisfies [
    string,
    Partial<CodeMirrorSetupOpts>,
    Partial<ExperimentalFeatures>,
  ][])(
    "no style module is built per editor (%s)",
    (_name, config, experimental) => {
      store.set(configOverridesAtom, { experimental });
      const styleModules = () =>
        EditorState.create({ extensions: setup(config) }).facet(
          EditorView.styleModule,
        );

      const first = styleModules();
      const second = styleModules();

      expect(second).toHaveLength(first.length);
      const perEditor = second.filter((mod, i) => mod !== first[i]);
      expect(perEditor.map((mod) => mod.getRules())).toEqual([]);
    },
  );

  test("mounting another editor does not rewrite the stylesheet", () => {
    const mount = () =>
      new EditorView({
        state: EditorState.create({ extensions: setup() }),
        parent: document.body,
      });
    const first = mount();
    const styleTag = document.head.querySelector("style");
    invariant(styleTag, "CodeMirror did not mount a style tag");
    const observer = new MutationObserver(() => undefined);
    observer.observe(styleTag, { childList: true, characterData: true });

    const second = mount();

    try {
      expect(observer.takeRecords()).toEqual([]);
    } finally {
      observer.disconnect();
      first.destroy();
      second.destroy();
    }
  });
});

function openInlineEditPrompt(view: EditorView, prompt: string) {
  view.dispatch({ selection: { anchor: 0, head: view.state.doc.length } });
  expect(showAiEditInput(view)).toBe(true);
  const input = view.dom.querySelector<HTMLInputElement>(".cm-ai-input");
  invariant(input, "The inline edit prompt must be available");
  input.value = prompt;
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

function submitInlineEdit(view: EditorView) {
  const generate = view.dom.querySelector<HTMLButtonElement>(
    ".cm-ai-generate-button",
  );
  invariant(generate, "The inline edit prompt must have a Generate button");
  generate.click();
}

test("retries the same inline edit prompt after an AI dependency error", async () => {
  const previousConnection = store.get(connectionAtom);
  store.set(connectionAtom, { state: ConnectionState.OPEN });
  const fetch = vi
    .spyOn(globalThis, "fetch")
    .mockResolvedValueOnce(
      Response.json(
        { detail: "AI assistance requires pydantic-ai-slim." },
        { status: 500 },
      ),
    )
    .mockResolvedValueOnce(
      new Response(
        'data: {"type":"data-cell-completion","data":{"code":"x = 2"}}\n\n' +
          'data: {"type":"finish","finishReason":"stop"}\n\n' +
          "data: [DONE]\n\n",
        { headers: { "Content-Type": "text/event-stream" } },
      ),
    );
  const view = new EditorView({
    doc: "x = 1",
    extensions: setup({ enableAI: true, inlineAiTooltip: true }),
    parent: document.body,
  });

  try {
    const prompt = "Change x to 2";
    openInlineEditPrompt(view, prompt);
    submitInlineEdit(view);
    await vi.waitFor(() => {
      expect(fetch).toHaveBeenCalledOnce();
      expect(
        view.dom.querySelector(".cm-ai-loading-container[hidden]"),
      ).not.toBeNull();
    });
    expect(
      view.dom.querySelector<HTMLInputElement>(".cm-ai-input")?.value,
    ).toBe(prompt);
    expect(view.state.doc.toString()).toBe("x = 1");

    submitInlineEdit(view);
    await vi.waitFor(() => expect(view.state.doc.toString()).toBe("x = 2"));
    expect(fetch).toHaveBeenCalledTimes(2);
  } finally {
    view.destroy();
    fetch.mockRestore();
    store.set(connectionAtom, previousConnection);
  }
});

test("canceling an inline edit aborts its pending HTTP request", async () => {
  const previousConnection = store.get(connectionAtom);
  store.set(connectionAtom, { state: ConnectionState.OPEN });
  const fetch = vi
    .spyOn(globalThis, "fetch")
    .mockImplementationOnce((_url, options) => {
      const signal = options?.signal;
      invariant(signal, "An inline edit request must be abortable");
      return new Promise((_resolve, reject) => {
        signal.addEventListener("abort", () => reject(signal.reason), {
          once: true,
        });
      });
    });
  const view = new EditorView({
    doc: "x = 1",
    extensions: setup({ enableAI: true, inlineAiTooltip: true }),
    parent: document.body,
  });

  try {
    openInlineEditPrompt(view, "Change x to 2");
    submitInlineEdit(view);
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledOnce());
    const signal = fetch.mock.calls[0]?.[1]?.signal;
    expect(signal?.aborted).toBe(false);

    const cancel = view.dom.querySelector<HTMLButtonElement>(
      ".cm-ai-cancel-button",
    );
    invariant(cancel, "An in-flight inline edit must have a Cancel button");
    cancel.click();

    expect(signal?.aborted).toBe(true);
    expect(view.dom.querySelector(".cm-ai-input")).toBeNull();
    expect(view.state.doc.toString()).toBe("x = 1");
  } finally {
    view.destroy();
    fetch.mockRestore();
    store.set(connectionAtom, previousConnection);
  }
});
