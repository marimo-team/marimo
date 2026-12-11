/* Copyright 2026 Marimo. All rights reserved. */

import { fireEvent, render, waitFor, within } from "@testing-library/react";
import { describe, expect, it, onTestFinished, vi } from "vitest";
import { Radio } from "../RadioPlugin";

describe("Radio", () => {
  it("moves focus and selection with arrow keys inside a shadow root", async () => {
    const shadowHost = document.createElement("div");
    document.body.append(shadowHost);
    onTestFinished(() => shadowHost.remove());
    const container = document.createElement("div");
    const shadowRoot = shadowHost.attachShadow({ mode: "open" });
    shadowRoot.append(container);
    const setValue = vi.fn();

    render(
      <Radio
        label={null}
        inline={false}
        options={["One", "Two", "Three"]}
        value="One"
        setValue={setValue}
      />,
      { container },
    );
    const radios = within(container).getAllByRole("radio");
    radios[0].focus();

    fireEvent.keyDown(radios[0], { key: "ArrowDown", composed: true });

    await waitFor(() => expect(shadowRoot.activeElement).toBe(radios[1]));
    expect(setValue).toHaveBeenLastCalledWith("Two");
  });
});
