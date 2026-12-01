/* Copyright 2026 Marimo. All rights reserved. */
import { describe, expect, it } from "vitest";
import { parseOutline } from "@/core/dom/outline";
import { resolveOutlineEntries } from "../useActiveOutline";

describe("resolveOutlineEntries", () => {
  it.each([
    "Design from the portfolio",
    'Decorative Art of "Spanish California"',
    `The painter's "Study"`,
  ])("finds an id-less heading named %s", (name) => {
    const html = `<h3>${name}</h3>`;
    const output = document.createElement("div");
    output.innerHTML = html;
    document.body.append(output);

    const outline = parseOutline({
      mimetype: "text/html",
      timestamp: 0,
      channel: "output",
      data: html,
    });

    expect(
      resolveOutlineEntries(outline?.items ?? []).map(({ element }) => element),
    ).toEqual([output.firstElementChild]);
    output.remove();
  });
});
