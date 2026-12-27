/* Copyright 2026 Marimo. All rights reserved. */
import { describe, expect, it } from "vitest";
import { RequestId } from "@/core/network/DeferredRequestRegistry";
import { Autocompleter } from "../Autocompleter";

describe("Jedi documentation", () => {
  const message = {
    completion_id: RequestId.create(),
    prefix_length: 1,
    options: [
      {
        name: "f",
        type: "function",
        completion_info:
          '<code>f(x)</code><img src="x" onerror="alert(1)"><script>alert(2)</script>',
      },
    ],
  };

  it("removes executable markup from completion info", async () => {
    const [option] = Autocompleter.asCompletionResult(1, message).options;
    const info = option.info;
    if (typeof info !== "function") {
      throw new Error("Expected a completion info renderer");
    }
    const node = await info(option);
    expect(node).toBeInstanceOf(HTMLElement);
    const dom = node as HTMLElement;
    expect(dom.querySelector("script, [onerror]")).toBeNull();
    expect(dom.querySelector("code")?.textContent).toBe("f(x)");
  });

  it("shares sanitized hover HTML with live documentation", () => {
    const tooltip = Autocompleter.asHoverTooltip({ position: 1, message });
    expect(tooltip?.html).toContain("<code>f(x)</code>");
    expect(tooltip?.html).not.toMatch(/onerror|<script/);
  });
});
