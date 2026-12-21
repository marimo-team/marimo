/* Copyright 2026 Marimo. All rights reserved. */
import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ChartSkeleton } from "../chart-skeleton";

describe("ChartSkeleton", () => {
  it("renders static bars and reserves space for the chart", () => {
    const { container } = render(
      <ChartSkeleton seed="col" width={80} height={40} />,
    );
    const root = container.firstElementChild as HTMLElement;

    expect(root.children.length).toBeGreaterThan(0);
    expect(container.querySelector(".animate-pulse")).toBeNull();
    // Requires a definite size, since skipped contents contribute none.
    expect(root.style.contentVisibility).toBe("auto");
    expect(root.style.width).toBe("80px");
    expect(root.style.height).toBe("40px");
  });
});
