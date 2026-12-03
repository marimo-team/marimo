/* Copyright 2026 Marimo. All rights reserved. */
import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ChartSkeleton } from "../chart-skeleton";

describe("ChartSkeleton", () => {
  it("lets the browser skip its pulse animation while off-screen", () => {
    const { container } = render(
      <ChartSkeleton seed="col" width={80} height={40} />,
    );
    const root = container.firstElementChild as HTMLElement;

    expect(root.querySelectorAll(".animate-pulse").length).toBeGreaterThan(0);
    // Requires a definite size, since skipped contents contribute none.
    expect(root.style.contentVisibility).toBe("auto");
    expect(root.style.width).toBe("80px");
    expect(root.style.height).toBe("40px");
  });
});
