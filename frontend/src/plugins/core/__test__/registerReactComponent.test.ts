/* Copyright 2026 Marimo. All rights reserved. */

import { act, render } from "@testing-library/react";
import { createStore, Provider } from "jotai";
import { createElement } from "react";
import ReactDOM from "react-dom/client";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { z } from "zod";
import { MockExecutions } from "@/__mocks__/executions";
import { MarimoValueInputEvent } from "@/core/dom/events";
import { FUNCTIONS_REGISTRY } from "@/core/functions/FunctionRegistry";
import type { FunctionCallResultMessage } from "@/core/kernel/messages";
import { viewStateAtom } from "@/core/mode";
import { ModelRpcError, type NotebookReplica } from "@/core/notebook/replica";
import { CellNotInitializedError, FunctionNotFoundError } from "@/utils/errors";
import { FilterGroupSchema } from "../../impl/data-frames/schema";
import {
  isCustomMarimoElement,
  PluginSlot,
  registerReactComponent,
} from "../registerReactComponent";
import { rpc, type PluginFunctions } from "../rpc";

vi.mock("@/core/functions/FunctionRegistry", () => ({
  FUNCTIONS_REGISTRY: { request: vi.fn() },
}));

const requestMock = vi.mocked(FUNCTIONS_REGISTRY.request);

// Each custom element name can only be registered once per jsdom window,
// so we use a counter to generate unique tag names across tests.
let tagCounter = 0;
function uniqueTag(base: string) {
  return `marimo-test-${base}-${++tagCounter}`;
}

function makePlugin(tagName: string) {
  return {
    tagName,
    validator: z.any(),
    render: () => null as never,
  };
}

describe("stylesheet copying", () => {
  afterEach(() => {
    delete (Document.prototype as Partial<Document>).adoptedStyleSheets;
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  test.each([
    {
      name: "linked stylesheet",
      href: "http://localhost/assets/index.css",
      title: "marimo-linked-test",
      expectedBaseURL: "http://localhost/assets/index.css",
    },
    {
      name: "inline stylesheet",
      href: null,
      title: "marimo-inline-test",
      expectedBaseURL: document.baseURI,
    },
  ])(
    "preserves the base URL of a $name",
    ({ href, title, expectedBaseURL }) => {
      const constructedStyleSheet = {
        replaceSync: vi.fn(),
      } as unknown as CSSStyleSheet;
      const constructor = vi.fn(function () {
        return constructedStyleSheet;
      });
      constructor.prototype.replace = vi.fn();
      vi.stubGlobal("CSSStyleSheet", constructor);
      Object.defineProperty(Document.prototype, "adoptedStyleSheets", {
        configurable: true,
        value: [],
      });

      const source = {
        cssRules: [],
        href,
        ownerNode: null,
        title,
      } as unknown as CSSStyleSheet;
      vi.spyOn(document, "styleSheets", "get").mockReturnValue([
        source,
      ] as unknown as StyleSheetList);

      const tag = uniqueTag("stylesheet-base-url");
      registerReactComponent(makePlugin(tag));
      document.createElement(tag);

      expect(constructor).toHaveBeenCalledWith({ baseURL: expectedBaseURL });
    },
  );
});

describe("isCustomMarimoElement", () => {
  test("returns false for null", () => {
    expect(isCustomMarimoElement(null)).toBe(false);
  });

  test("returns false for a regular HTMLElement", () => {
    const div = document.createElement("div");
    expect(isCustomMarimoElement(div)).toBe(false);
  });

  test("returns false for a non-HTMLElement", () => {
    const svg = document.createElementNS(
      "http://www.w3.org/2000/svg",
      "circle",
    );
    expect(isCustomMarimoElement(svg as Element)).toBe(false);
  });

  test("returns true for a registered marimo custom element", () => {
    const tag = uniqueTag("is-custom");
    registerReactComponent(makePlugin(tag));
    const el = document.createElement(tag);
    expect(isCustomMarimoElement(el)).toBe(true);
  });

  test("returns false for an element with wrong __type__ value", () => {
    const div = document.createElement("div") as unknown as HTMLElement & {
      __type__: string;
    };
    div.__type__ = "something_else";
    expect(isCustomMarimoElement(div)).toBe(false);
  });
});

describe("connectedCallback - light DOM nesting detection", () => {
  // oxlint-disable-next-line typescript/no-explicit-any
  let createRootSpy: any;
  const mockRoot = {
    render: vi.fn(),
    unmount: vi.fn(),
  };

  beforeEach(() => {
    createRootSpy = vi
      .spyOn(ReactDOM, "createRoot")
      .mockReturnValue(mockRoot as unknown as ReactDOM.Root);
  });

  afterEach(() => {
    createRootSpy.mockRestore();
    mockRoot.render.mockClear();
    mockRoot.unmount.mockClear();
  });

  test("skips mounting when element is a light DOM child of another marimo element", () => {
    const parentTag = uniqueTag("parent");
    const childTag = uniqueTag("child");
    registerReactComponent(makePlugin(parentTag));
    registerReactComponent(makePlugin(childTag));

    const parent = document.createElement(parentTag);
    const child = document.createElement(childTag);
    parent.append(child);

    createRootSpy.mockClear();
    document.body.append(parent);

    // Only the parent should mount; the child is skipped because it
    // detects a marimo ancestor in the light DOM.
    expect(createRootSpy).toHaveBeenCalledTimes(1);
    expect(createRootSpy).toHaveBeenCalledWith(parent.shadowRoot);

    parent.remove();
  });

  test("mounts when element is not nested inside a marimo element", () => {
    const tag = uniqueTag("standalone");
    registerReactComponent(makePlugin(tag));

    const el = document.createElement(tag);
    createRootSpy.mockClear();

    document.body.append(el);

    expect(createRootSpy).toHaveBeenCalledTimes(1);
    expect(createRootSpy).toHaveBeenCalledWith(el.shadowRoot);

    el.remove();
  });

  test("mounts when nested inside a regular (non-marimo) element", () => {
    const tag = uniqueTag("in-div");
    registerReactComponent(makePlugin(tag));

    const wrapper = document.createElement("div");
    const el = document.createElement(tag);
    wrapper.append(el);

    createRootSpy.mockClear();
    document.body.append(wrapper);

    expect(createRootSpy).toHaveBeenCalledTimes(1);
    expect(createRootSpy).toHaveBeenCalledWith(el.shadowRoot);

    wrapper.remove();
  });

  test("skips mounting for deeply nested marimo element through non-marimo wrappers", () => {
    const outerTag = uniqueTag("outer");
    const innerTag = uniqueTag("inner");
    registerReactComponent(makePlugin(outerTag));
    registerReactComponent(makePlugin(innerTag));

    const outer = document.createElement(outerTag);
    const div = document.createElement("div");
    const inner = document.createElement(innerTag);

    // Structure: outer > div > inner
    outer.append(div);
    div.append(inner);

    createRootSpy.mockClear();
    document.body.append(outer);

    // Only outer mounts; inner is skipped because a marimo ancestor
    // is found when traversing through the intermediate div.
    expect(createRootSpy).toHaveBeenCalledTimes(1);
    expect(createRootSpy).toHaveBeenCalledWith(outer.shadowRoot);

    outer.remove();
  });

  test("mounts both sibling marimo elements (neither is a child of the other)", () => {
    const tagA = uniqueTag("sibling-a");
    const tagB = uniqueTag("sibling-b");
    registerReactComponent(makePlugin(tagA));
    registerReactComponent(makePlugin(tagB));

    const wrapper = document.createElement("div");
    const a = document.createElement(tagA);
    const b = document.createElement(tagB);
    wrapper.append(a);
    wrapper.append(b);

    createRootSpy.mockClear();
    document.body.append(wrapper);

    // Both siblings should mount since neither is a child of the other.
    expect(createRootSpy).toHaveBeenCalledTimes(2);

    wrapper.remove();
  });

  test("mounts when element is inside the shadow DOM of another marimo element", () => {
    const outerTag = uniqueTag("shadow-outer");
    const innerTag = uniqueTag("shadow-inner");
    registerReactComponent(makePlugin(outerTag));
    registerReactComponent(makePlugin(innerTag));

    const outer = document.createElement(outerTag);
    const inner = document.createElement(innerTag);

    // Place the inner element inside the outer element's shadow root,
    // simulating how getChildren() -> renderHTML() re-creates children
    // in the shadow DOM. parentElement traversal stays within the
    // shadow root boundary, so inner should NOT detect outer as an
    // ancestor and should mount normally.
    outer.shadowRoot?.append(inner);

    createRootSpy.mockClear();
    document.body.append(outer);

    // Both elements should mount: outer in the document, inner in the
    // shadow root (parentElement traversal doesn't cross shadow boundary).
    expect(createRootSpy).toHaveBeenCalledTimes(2);

    outer.remove();
  });
});

describe("plugin function: not-found recovery", () => {
  const NOT_FOUND: FunctionCallResultMessage = {
    function_call_id:
      "call-id" as FunctionCallResultMessage["function_call_id"],
    status: { code: "error", message: "Function not found" },
    found: false,
    return_value: null,
  };
  const OK: FunctionCallResultMessage = {
    function_call_id:
      "call-id" as FunctionCallResultMessage["function_call_id"],
    status: { code: "ok" },
    found: true,
    return_value: { ok: true },
  };

  // Mount a plugin exposing a single callable function and resolve the
  // function map that PluginSlot hands to render(), so tests can invoke the
  // request path directly.
  async function mountWithFunction(): Promise<
    (args: Record<string, unknown>) => Promise<unknown>
  > {
    const tag = uniqueTag("fn");
    let captured:
      | ((args: Record<string, unknown>) => Promise<unknown>)
      | undefined;
    registerReactComponent({
      tagName: tag,
      validator: z.any(),
      functions: { run: { input: z.any(), output: z.any() } },
      render: ({ functions }) => {
        captured = (functions as Record<string, typeof captured>).run;
        return null as never;
      },
    });

    const wrapper = document.createElement("marimo-ui-element");
    wrapper.setAttribute("object-id", "test-object-id");
    const el = document.createElement(tag);
    wrapper.append(el);
    document.body.append(wrapper);

    await vi.waitFor(() => expect(captured).toBeDefined());
    return captured as (args: Record<string, unknown>) => Promise<unknown>;
  }

  beforeEach(() => {
    requestMock.mockReset();
  });

  afterEach(() => {
    document.body.innerHTML = "";
  });

  test("retries on found:false and resolves once the function appears", async () => {
    const run = await mountWithFunction();
    requestMock.mockResolvedValueOnce(NOT_FOUND).mockResolvedValueOnce(OK);

    await expect(run({})).resolves.toEqual({ ok: true });
    expect(requestMock).toHaveBeenCalledTimes(2);
  });

  test("throws FunctionNotFoundError after retries are exhausted", async () => {
    const run = await mountWithFunction();
    requestMock.mockResolvedValue(NOT_FOUND);

    await expect(run({})).rejects.toBeInstanceOf(FunctionNotFoundError);
    // Initial attempt plus three retries.
    expect(requestMock).toHaveBeenCalledTimes(4);
  });

  test("does not retry once the function is found (found:true)", async () => {
    const run = await mountWithFunction();
    requestMock.mockResolvedValue({
      function_call_id:
        "call-id" as FunctionCallResultMessage["function_call_id"],
      status: { code: "error", message: "boom" },
      found: true,
      return_value: null,
    });

    const promise = run({});
    await expect(promise).rejects.toThrow("boom");
    expect(requestMock).toHaveBeenCalledTimes(1);
  });
});

describe("plugin function: model messaging", () => {
  function mount(marked: boolean, inCell = false, legacyFunctions?: string[]) {
    const store = createStore();
    const replica = MockExecutions.seed(store, []);
    const callModel = vi.fn<NotebookReplica["callModel"]>();
    replica.callModel = callModel;
    store.set(viewStateAtom, { mode: "edit", cellAnchor: null });
    const wrapper = document.createElement("marimo-ui-element");
    wrapper.setAttribute("object-id", "table-1");
    wrapper.toggleAttribute("data-host-model", marked);
    const host = document.createElement("div");
    wrapper.append(host);
    if (inCell) {
      const cell = document.createElement("div");
      cell.id = "cell-table";
      cell.append(wrapper);
    }
    let functions: PluginFunctions = {};
    render(
      createElement(
        Provider,
        { store },
        createElement(PluginSlot, {
          hostElement: host,
          getInitialValue: () => 0,
          plugin: {
            tagName: "marimo-test-table",
            validator: z.any(),
            model: {
              contract: "marimo.ui.table.v1",
              legacyFunctions,
              isValue: (value): value is number => typeof value === "number",
            },
            functions: {
              get_size_bytes: rpc
                .input(z.object({}))
                .output(z.object({ size_bytes: z.number() })),
              search: rpc
                .input(
                  z.object({
                    sort: z.array(z.unknown()).optional(),
                    query: z.string().optional(),
                    filters: FilterGroupSchema.optional(),
                    page_number: z.number(),
                    page_size: z.number(),
                  }),
                )
                .output(z.object({ data: z.array(z.unknown()) })),
            },
            render: (props) => {
              functions = props.functions;
              return createElement("div");
            },
          },
        }),
      ),
    );
    return { functions, callModel, store, wrapper };
  }

  beforeEach(() => {
    requestMock.mockReset();
    requestMock.mockResolvedValue({
      function_call_id:
        "call-id" as FunctionCallResultMessage["function_call_id"],
      status: { code: "ok" },
      found: true,
      return_value: { size_bytes: 64 },
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  test("validates input and output for model calls", async () => {
    const { functions, callModel } = mount(true);
    callModel
      .mockResolvedValueOnce({ size_bytes: 32 })
      .mockResolvedValueOnce({ size_bytes: "invalid" });
    await expect(functions.get_size_bytes(null)).rejects.toThrow(
      "expected object",
    );
    expect(callModel).not.toHaveBeenCalled();
    await expect(functions.get_size_bytes({})).resolves.toEqual({
      size_bytes: 32,
    });
    expect(callModel).toHaveBeenCalledExactlyOnceWith(
      "table-1",
      "marimo.ui.table.v1",
      "get_size_bytes",
      {},
    );
    await expect(functions.get_size_bytes({})).rejects.toThrow(
      "expected number",
    );
    expect(requestMock).not.toHaveBeenCalled();
  });

  test("sends a search through the model and omits undefined arguments", async () => {
    const { functions, callModel } = mount(true);
    const result = { data: [{ city: "Lyon" }] };
    callModel.mockResolvedValue(result);
    const page = {
      query: "",
      page_number: 0,
      page_size: 10,
      filters: {
        type: "group",
        operator: "and",
        children: [],
        negate: false,
      },
    };
    await expect(
      functions.search({ ...page, sort: undefined }),
    ).resolves.toEqual(result);
    expect(callModel).toHaveBeenCalledExactlyOnceWith(
      "table-1",
      "marimo.ui.table.v1",
      "search",
      page,
    );
    expect(requestMock).not.toHaveBeenCalled();
  });

  test("sends a long-running function through its legacy transport", async () => {
    const { functions, callModel } = mount(true, false, ["get_size_bytes"]);
    await expect(functions.get_size_bytes({})).resolves.toEqual({
      size_bytes: 64,
    });
    expect(requestMock).toHaveBeenCalledTimes(1);
    expect(callModel).not.toHaveBeenCalled();
  });

  test("uses the model call while presenting an edit session", async () => {
    const { functions, callModel, store } = mount(true);
    callModel.mockResolvedValue({ size_bytes: 32 });
    store.set(viewStateAtom, { mode: "present", cellAnchor: null });
    await expect(functions.get_size_bytes({})).resolves.toEqual({
      size_bytes: 32,
    });
    expect(callModel).toHaveBeenCalledTimes(1);
    expect(requestMock).not.toHaveBeenCalled();
  });

  test.each([false, true])(
    "blocks RPC from an uninitialized cell (host model: %s)",
    async (marked) => {
      const { functions, callModel } = mount(marked, true);
      await expect(functions.get_size_bytes({})).rejects.toBeInstanceOf(
        CellNotInitializedError,
      );
      expect(callModel).not.toHaveBeenCalled();
      expect(requestMock).not.toHaveBeenCalled();
    },
  );

  test("a replacement model receives only new calls", async () => {
    const { functions, callModel, wrapper } = mount(true);
    const reply = Promise.withResolvers<never>();
    callModel
      .mockReturnValueOnce(reply.promise)
      .mockResolvedValueOnce({ size_bytes: 64 });
    const pending = functions.get_size_bytes({});
    wrapper.setAttribute("object-id", "table-2");
    reply.reject(
      new ModelRpcError("not-found", "The model does not offer this function"),
    );
    await expect(pending).rejects.toBeInstanceOf(FunctionNotFoundError);
    expect(callModel).toHaveBeenCalledExactlyOnceWith(
      "table-1",
      "marimo.ui.table.v1",
      "get_size_bytes",
      {},
    );
    expect(requestMock).not.toHaveBeenCalled();
    await expect(functions.get_size_bytes({})).resolves.toEqual({
      size_bytes: 64,
    });
    expect(callModel).toHaveBeenLastCalledWith(
      "table-2",
      "marimo.ui.table.v1",
      "get_size_bytes",
      {},
    );
  });

  test.each([
    { case: "an unmarked table", marked: false, isStatic: false },
    { case: "a static export", marked: true, isStatic: true },
  ])("uses the legacy call for $case", async ({ marked, isStatic }) => {
    if (isStatic) {
      vi.stubGlobal("__MARIMO_STATIC__", { files: {} });
    }
    const { functions, callModel } = mount(marked, isStatic);
    await expect(functions.get_size_bytes({})).resolves.toEqual({
      size_bytes: 64,
    });
    expect(callModel).not.toHaveBeenCalled();
    expect(requestMock).toHaveBeenCalledExactlyOnceWith({
      functionName: "get_size_bytes",
      namespace: "table-1",
      args: {},
    });
  });
});

describe("mounted element: value dispatch", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  test("a functional update from a plugin reaches document once with the host element", async () => {
    const tag = uniqueTag("value");
    let setValue: ((v: (prev: number) => number) => void) | undefined;
    registerReactComponent<number>({
      tagName: tag,
      validator: z.any(),
      render: (props) => {
        setValue = props.setValue;
        return null as never;
      },
    });

    const wrapper = document.createElement("marimo-ui-element");
    wrapper.setAttribute("object-id", "value-object-id");
    const el = document.createElement(tag);
    el.dataset.initialValue = "0";
    wrapper.append(el);
    document.body.append(wrapper);
    await vi.waitFor(() => expect(setValue).toBeDefined());

    const seen: Array<{ value: unknown; element: HTMLElement }> = [];
    const listener = (e: Event) => {
      seen.push(
        (e as CustomEvent<{ value: unknown; element: HTMLElement }>).detail,
      );
    };
    document.addEventListener(MarimoValueInputEvent.TYPE, listener);
    await act(async () => {
      setValue?.((prev) => prev + 1);
      setValue?.((prev) => prev + 1);
    });
    document.removeEventListener(MarimoValueInputEvent.TYPE, listener);

    expect(seen.map((s) => s.value)).toEqual([1, 2]);
    expect(seen.every((s) => s.element === el)).toBe(true);
  });
});
