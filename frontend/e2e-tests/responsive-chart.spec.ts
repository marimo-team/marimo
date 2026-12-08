/* Copyright 2026 Marimo. All rights reserved. */

import { expect, test } from "@playwright/test";
import { getAppUrl } from "../playwright.config";
import { pressShortcut } from "./helper";

test("revealing a chart restores its width after the viewport resized while hidden", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1200, height: 900 });
  await page.goto(getAppUrl("responsive_chart.py"));
  await page.locator(".marimo-cell").first().waitFor();
  await pressShortcut(page, "global.runStale");
  await page.addStyleTag({
    content: ".vega-embed .chart-wrapper { width: 600px; height: 200px; }",
  });
  const host = page.locator(".vega-embed");
  const canvas = host.locator("canvas");
  const width = () => canvas.evaluate((el) => Number(el.getAttribute("width")));
  await expect.poll(width).toBeGreaterThan(500);
  const initialWidth = await width();

  await host.evaluate((el) => {
    el.style.display = "none";
  });
  await page.setViewportSize({ width: 1200, height: 800 });
  await expect.poll(width).toBeLessThan(initialWidth);

  await host.evaluate((el) => el.style.removeProperty("display"));
  await expect.poll(width).toBe(initialWidth);
});
