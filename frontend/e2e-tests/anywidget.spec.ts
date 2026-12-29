/* Copyright 2026 Marimo. All rights reserved. */

import { expect, test } from "@playwright/test";
import { getAppUrl } from "../playwright.config";
import { pressShortcut } from "./helper";
import { waitForMarimoApp } from "./test-utils";

test("raw and wrapped views draw with the bytes from each preceding save", async ({
  page,
}) => {
  const legacy: string[] = [];
  await page.route(/\/api\/kernel\/(set_model_value|set_ui_element_value)/, (route) => {
    legacy.push(route.request().url());
    return route.abort();
  });
  await page.goto(getAppUrl("widget_traits.py"));
  await waitForMarimoApp(page);
  await pressShortcut(page, "global.runStale");

  const views = page.getByRole("button", { name: "white 0" });
  await expect(views).toHaveCount(2);
  await views.first().click();
  await expect(page.getByRole("button", { name: "blue 2" })).toHaveCount(2);
  await expect(page.getByText("red1 blue2", { exact: true })).toHaveCount(2);
  await expect(
    page.getByText("Python saw blue with pixel 2", { exact: true }),
  ).toBeVisible();

  await page.reload();
  await waitForMarimoApp(page);
  await expect(page.getByRole("button", { name: "blue 2" })).toHaveCount(2);
  await expect(page.getByText("red1 blue2", { exact: true })).toHaveCount(0);
  expect(legacy).toEqual([]);
});
