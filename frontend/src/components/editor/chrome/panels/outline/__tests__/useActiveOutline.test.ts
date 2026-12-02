/* Copyright 2026 Marimo. All rights reserved. */
import { describe, expect, it } from "vitest";
import { cellId } from "@/__tests__/branded";
import { CellOutputId } from "@/core/cells/ids";
import { parseOutline } from "@/core/dom/outline";
import { outlineLocators, resolveOutlineTargets } from "../useActiveOutline";

describe("resolveOutlineTargets", () => {
  it.each([
    "Design from the portfolio",
    'Decorative Art of "Spanish California"',
    `The painter's "Study"`,
  ])("finds an id-less heading named %s", (name) => {
    const html = `<h3>${name}</h3>`;
    const id = cellId("test");
    const output = document.createElement("div");
    output.id = CellOutputId.create(id);
    output.dataset.cellRole = "output";
    output.innerHTML = html;
    document.body.append(output);

    const outline = parseOutline({
      mimetype: "text/html",
      timestamp: 0,
      channel: "output",
      data: html,
    });

    expect(
      resolveOutlineTargets(
        outlineLocators(
          outline?.items.map((item) => ({ ...item, cellId: id })) ?? [],
        ),
      ).map(({ element }) => element),
    ).toEqual([output.firstElementChild]);
    output.remove();
  });
});
