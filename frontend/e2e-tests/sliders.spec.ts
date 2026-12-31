/* Copyright 2026 Marimo. All rights reserved. */

import { expect, test } from "@playwright/test";
import { getAppUrl } from "../playwright.config";
import { pressShortcut } from "./helper";
import { waitForMarimoApp } from "./test-utils";

test.beforeEach(async ({ page }) => {
  await page.goto(getAppUrl("sliders.py"));
  await waitForMarimoApp(page);
  await pressShortcut(page, "global.runStale");
});

test("both views write step indices and show the selected Python value", async ({ page }) => {
  const views = page.getByRole("slider", { name: "Size", exact: true });
  await expect(views).toHaveCount(2);
  await expect(page.getByText("Selected size is 3", { exact: true })).toBeVisible();
  for (const [view, key, index, value] of [
    [views.first(), "End", 2, 6],
    [views.last(), "Home", 0, 1],
    [views.first(), "ArrowRight", 1, 3],
  ] as const) {
    await expect(view).toHaveAttribute("tabindex", "0");
    const response = page.waitForResponse((res) =>
      res.request().method() === "PATCH" && res.url().includes("/models/"),
    );
    await view.press(key);
    const write = await response;
    expect(write.status()).toBe(200);
    expect(write.request().postDataJSON()).toEqual({ state: { value: index } });
    await expect(views.first()).toHaveAttribute("aria-valuenow", String(index));
    await expect(views.last()).toHaveAttribute("aria-valuenow", String(index));
    await expect(page.getByText(`Selected size is ${value}`, { exact: true })).toBeVisible();
  }
});

for (const label of ["Repeating step", "Editable value"]) {
  test(`${label} keeps its track stable while dragging`, async ({ page }) => {
    const thumb = page.getByRole("slider", { name: label, exact: true });
    await expect(thumb).toBeVisible();
    await thumb.scrollIntoViewIfNeeded();
    await thumb.focus();
    await page.keyboard.press("Home");
    await expect(thumb).toHaveAttribute("aria-valuenow", "0");
    const plugin = page.locator("marimo-slider").filter({ has: thumb });
    const track = plugin.getByTestId("track");
    const initialTrack = await track.boundingBox();
    const initialThumb = await thumb.boundingBox();
    if (!initialTrack || !initialThumb) {
      throw new Error("Slider must have measurable track and thumb bounds");
    }

    const y = initialThumb.y + initialThumb.height / 2;
    await page.mouse.move(initialThumb.x + initialThumb.width / 2, y);
    await page.mouse.down();

    let previousValue = 0;
    let previousX = initialThumb.x;
    for (const fraction of [0.01, 0.2, 0.6, 1]) {
      await page.mouse.move(initialTrack.x + fraction * initialTrack.width, y);
      const value = Number(await thumb.getAttribute("aria-valuenow"));
      const trackBox = await track.boundingBox();
      const thumbBox = await thumb.boundingBox();
      if (!trackBox || !thumbBox) {
        throw new Error("Slider bounds disappeared during dragging");
      }
      expect(Math.abs(trackBox.width - initialTrack.width)).toBeLessThan(0.5);
      expect(Math.abs(trackBox.x - initialTrack.x)).toBeLessThan(0.5);
      expect(value).toBeGreaterThan(previousValue);
      expect(thumbBox.x).toBeGreaterThan(previousX);
      previousValue = value;
      previousX = thumbBox.x;
    }
    await page.mouse.up();
  });
}
