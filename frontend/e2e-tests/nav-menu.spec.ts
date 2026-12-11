/* Copyright 2026 Marimo. All rights reserved. */

import { expect, test } from "@playwright/test";
import { getAppUrl } from "../playwright.config";

const appUrl = getAppUrl("nav_menu.py");

test("mobile sidebar dismisses on navigation and preserves other interactions", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(appUrl);

  const trigger = page.getByRole("button", { name: "Open sidebar" });
  const sheet = page.getByRole("dialog");
  await trigger.click();
  await sheet.getByRole("textbox", { name: "Filter" }).fill("test");
  await expect(sheet).toBeVisible();

  await sheet.getByRole("link", { name: "Second page", exact: true }).click();
  await expect(page).toHaveURL(/#section2$/);
  await expect(sheet).not.toBeVisible();
  await expect(
    page.getByText("Second page content", { exact: true }),
  ).toBeVisible();

  await trigger.click();
  const firstPage = sheet.getByRole("link", {
    name: "First page",
    exact: true,
  });
  await firstPage.focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/#section1$/);
  await expect(sheet).not.toBeVisible();
  await expect(
    page.getByText("First page content", { exact: true }),
  ).toBeVisible();

  await trigger.click();
  const popupPromise = page.waitForEvent("popup");
  await sheet.getByRole("link", { name: "External page" }).click();
  const popup = await popupPromise;
  await popup.close();
  await expect(sheet).toBeVisible();
});

test("desktop sidebar stays visible after navigation", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(appUrl);
  const sidebar = page.locator("aside.app-sidebar");
  await sidebar.getByRole("link", { name: "Second page", exact: true }).click();
  await expect(page).toHaveURL(/#section2$/);
  await expect(sidebar).toBeVisible();
  await expect(
    page.getByText("Second page content", { exact: true }),
  ).toBeVisible();
});

test("nav menu dropdown is not clipped by the cell output area", async ({
  page,
}) => {
  await page.goto(appUrl);

  const trigger = page.getByRole("button", { name: "Links" }).first();
  await trigger.scrollIntoViewIfNeeded();
  await trigger.hover();

  const link = page.getByRole("link", { name: "GitHub" }).first();
  await expect(link).toBeVisible();
  // The dropdown is portaled out of the cell's overflow container; a trial
  // click performs Playwright's hit-target check, which fails if the link is
  // clipped or covered by the cell output area, without navigating away.
  await link.click({ trial: true });
});
