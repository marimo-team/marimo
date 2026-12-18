/* Copyright 2026 Marimo. All rights reserved. */
import { expect, test } from "@playwright/test";
import { getAppUrl } from "../playwright.config";
import { createCellBelow, maybeRestartKernel, runCell } from "./helper";

const appUrl = getAppUrl("bugs.py");
test.beforeEach(async ({ page }, info) => {
  await page.goto(appUrl);
  if (info.retry) {
    await page.reload();
    await maybeRestartKernel(page);
  }
});

test("clicking the center of the Scratchpad tab keeps the editor interactive", async ({
  page,
}) => {
  await page.waitForLoadState("networkidle");
  await page.getByTestId("footer-panel").click();
  await page.getByText("Scratchpad", { exact: true }).click();
  const editor = page.locator("#cell-__scratch__ .cm-content").first();
  await editor.click({ position: { x: 5, y: 10 } });
  await expect(editor).toBeFocused();
  await page.keyboard.insertText("22 + 20");
  await expect(editor).toContainText("22 + 20");
  await page.getByTestId("scratchpad-run-button").click();
  await expect(page.locator("#cell-__scratch__")).toContainText("42");
});

/**
 * This test makes sure that downstream UI elements are re-initialized when
 * upstream source cells are re-run.
 */
test("correctly initializes cells", async ({ page }) => {
  // Is initialized to 1
  const number = page
    .getByTestId("marimo-plugin-number-input")
    .locator("input");
  await expect(number).toBeVisible();
  await expect(number.inputValue()).resolves.toBe("1");

  // Change the value to 5
  await number.fill("5");
  await number.blur();

  // Create a new cell, add `bug_1` to it, and run it
  await createCellBelow({
    page,
    cellSelector: "text=bug 1",
    content: "bug_1",
    run: true,
  });

  // Check they are both 5
  let numberInputs = page
    .getByTestId("marimo-plugin-number-input")
    .locator("input");
  await expect(numberInputs).toHaveCount(2);
  await expect(numberInputs.first()).toHaveValue("5");
  await expect(numberInputs.last()).toHaveValue("5");

  // Run first cell
  await runCell({ page, cellSelector: "text=bug 1" });

  // Check each number input is 1
  numberInputs = page
    .getByTestId("marimo-plugin-number-input")
    .locator("input");
  await expect(numberInputs).toHaveCount(2);
  await expect(numberInputs.first()).toHaveValue("1");
  await expect(numberInputs.last()).toHaveValue("1");
});
