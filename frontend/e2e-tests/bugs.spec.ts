/* Copyright 2026 Marimo. All rights reserved. */
import { expect, test, type Page } from "@playwright/test";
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

async function expectScratchpadInteractive(page: Page) {
  const editor = page.locator("#cell-__scratch__ .cm-content").first();
  await editor.click({ position: { x: 5, y: 10 } });
  await expect(editor).toBeFocused();
  await page.keyboard.insertText("22 + 20");
  await expect(editor).toContainText("22 + 20");
  await page.getByTestId("scratchpad-run-button").click();
  await expect(page.locator("#cell-__scratch__")).toContainText("42");
}

async function openDeveloperPanel(page: Page) {
  await page.waitForLoadState("networkidle");
  await page.getByTestId("footer-panel").click();
  return page.getByRole("option", { name: "Scratchpad" });
}

test("clicking the center of the Scratchpad tab keeps the editor interactive", async ({
  page,
}) => {
  const tab = await openDeveloperPanel(page);
  await tab.click();
  await expectScratchpadInteractive(page);
});

test("clicking off-center of the Scratchpad tab keeps the editor interactive", async ({
  page,
}) => {
  const tab = await openDeveloperPanel(page);
  const box = await tab.boundingBox();
  if (!box) {
    throw new Error("Scratchpad tab is not visible");
  }
  await tab.click({
    position: { x: box.width / 2 - 12, y: box.height / 2 },
  });
  await expectScratchpadInteractive(page);
});

test("opening the Scratchpad tab with Enter keeps the editor interactive", async ({
  page,
}) => {
  const tab = await openDeveloperPanel(page);
  await tab.focus();
  await page.keyboard.press("Enter");
  await expectScratchpadInteractive(page);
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
