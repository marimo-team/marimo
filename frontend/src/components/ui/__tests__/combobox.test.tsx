/* Copyright 2026 Marimo. All rights reserved. */
import { act, fireEvent, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Combobox, ComboboxItem } from "../combobox";

describe("Combobox in full screen inside a shadow root", () => {
  let host: HTMLElement;
  let shadowRoot: ShadowRoot;
  let fullScreenElement: HTMLElement;

  beforeEach(() => {
    // jsdom doesn't implement scrollIntoView, which the command list calls.
    Element.prototype.scrollIntoView = vi.fn();

    host = document.createElement("div");
    shadowRoot = host.attachShadow({ mode: "open" });
    fullScreenElement = document.createElement("div");
    shadowRoot.append(fullScreenElement);
    document.body.append(host);

    // The browser retargets document.fullscreenElement to the shadow host and
    // reports the element itself on the shadow root.
    Object.defineProperty(document, "fullscreenElement", {
      configurable: true,
      get: () => host,
    });
    Object.defineProperty(shadowRoot, "fullscreenElement", {
      configurable: true,
      get: () => fullScreenElement,
    });
  });

  afterEach(() => {
    Reflect.deleteProperty(document, "fullscreenElement");
    host.remove();
  });

  it("focuses the search input when opened", async () => {
    const { getByRole } = render(
      <Combobox<string> placeholder="Select..." inputPlaceholder="Search...">
        <ComboboxItem value="apple">apple</ComboboxItem>
      </Combobox>,
      { container: fullScreenElement },
    );

    await act(async () => {
      fireEvent.click(getByRole("button"));
    });

    const input = shadowRoot.querySelector('input[placeholder="Search..."]');
    expect(input).not.toBeNull();
    expect(shadowRoot.activeElement).toBe(input);
  });
});
