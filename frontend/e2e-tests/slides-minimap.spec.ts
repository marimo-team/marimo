/* Copyright 2026 Marimo. All rights reserved. */

import { expect, test } from "@playwright/test";
import { copyFile } from "node:fs/promises";
import { getAppUrl } from "../playwright.config";
import { openCommandPalette } from "./helper";
import { waitForMarimoApp } from "./test-utils";

test("a slide label toggles the checkbox in the deck", async ({
  page,
}, testInfo) => {
  const notebook = testInfo.outputPath("slides_minimap.py");
  await copyFile(new URL("./py/slides_minimap.py", import.meta.url), notebook);
  const url = new URL(getAppUrl("slides_minimap.py"));
  url.searchParams.set("file", notebook);
  await page.goto(url.toString());
  await waitForMarimoApp(page);
  await expect(page.locator("#slide-checkbox")).toBeVisible();

  await page.addStyleTag({
    content: "#slide-checkbox { accent-color: rgb(217, 43, 91); }",
  });

  await openCommandPalette({ page, command: "Present as Slides" });

  const slide = page.locator(".reveal section.present");
  const checkbox = slide.locator("#slide-checkbox");
  const thumbnailCheckbox = page.locator(
    '[role="button"][data-cell-id] #slide-checkbox',
  );
  await expect(thumbnailCheckbox).toBeVisible();
  await expect(thumbnailCheckbox).toHaveCSS("accent-color", "rgb(217, 43, 91)");
  await expect(checkbox).not.toBeChecked();

  await slide.getByText("Toggle slide checkbox").click();
  await expect(checkbox).toBeChecked();
  await expect(thumbnailCheckbox).not.toBeChecked();
});
