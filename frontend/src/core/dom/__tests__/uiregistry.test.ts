/* Copyright 2026 Marimo. All rights reserved. */

import { afterEach, describe, expect, it } from "vitest";
import { cellId, uiElementId } from "@/__tests__/branded";
import { UIElementRegistry } from "../uiregistry";

describe("UIElementRegistry", () => {
  const registry = UIElementRegistry.INSTANCE;

  afterEach(() => registry.entries.clear());

  it("removes only the edited cell's elements when cell IDs share a prefix", () => {
    const removed = uiElementId("host-0");
    const retained = uiElementId("host-details-0");
    registry.set(removed, "old value");
    registry.set(retained, "current value");

    registry.removeElementsByCell(cellId("host"));

    expect(registry.has(removed)).toBe(false);
    expect(registry.lookupValue(retained)).toBe("current value");

    registry.removeElementsByCell(cellId("host-details"));

    expect(registry.has(retained)).toBe(false);
  });
});
