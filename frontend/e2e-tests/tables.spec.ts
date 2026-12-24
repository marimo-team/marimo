/* Copyright 2026 Marimo. All rights reserved. */

import { readFile } from "node:fs/promises";
import type { Table } from "@marimo-team/client/widgets/table";
import { test as base, expect, type Page } from "@playwright/test";
import { getAppUrl } from "../playwright.config";
import { pressShortcut } from "./helper";
import { waitForMarimoApp } from "./test-utils";

function blockLegacyRequests(pattern: RegExp) {
  return base.extend({
    page: async ({ page }, use) => {
      const legacy: string[] = [];
      await page.route(pattern, (route) => {
        legacy.push(route.request().url());
        return route.abort();
      });
      await use(page);
      expect(legacy).toEqual([]);
    },
  });
}

const test = blockLegacyRequests(/\/api\/kernel\/(function_call|set_ui_element_value)/);

async function waitForTableCall(page: Page, name: keyof typeof Table.rpcs) {
  const response = await page.waitForResponse((res) =>
    new URL(res.url()).pathname.endsWith(`/calls/${name}`),
  );
  expect(response.status()).toBe(200);
  return response.request().postDataJSON();
}

async function searchBothViews(page: Page) {
  await page.goto(getAppUrl("tables.py"));
  await waitForMarimoApp(page);
  await pressShortcut(page, "global.runStale");
  const tables = page.locator("marimo-table");
  await expect(tables).toHaveCount(2);
  const left = tables.first();
  const right = tables.last();
  const search = waitForTableCall(page, "search");
  await left.getByPlaceholder("Search...").fill("pear");
  await search;
  await expect(left.getByLabel("Select row")).toHaveCount(1);
  await expect(right.getByLabel("Select row")).toHaveCount(3);
  await right.getByPlaceholder("Search...").fill("apple");
  await expect(right.getByLabel("Select row")).toHaveCount(2);
  await expect(right.getByRole("cell", { name: "apple", exact: true })).toBeVisible();
  await expect(left.getByRole("cell", { name: "pear", exact: true })).toBeVisible();
  return { left, right };
}

test("export uses the caller's search", async ({ page }) => {
  const { left } = await searchBothViews(page);
  const metadata = waitForTableCall(page, "get_export_metadata");
  await left.getByRole("button", { name: "Export", exact: true }).click();
  await expect(page.getByRole("dialog", { name: "Export table" })).toBeVisible();
  await metadata;
  const response = waitForTableCall(page, "download_as");
  const file = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download CSV" }).click();
  expect(await response).toMatchObject({
    format: "csv",
    search: { query: "pear" },
  });
  const csv = await readFile(await (await file).path(), "utf8");
  expect(csv.trim().split(/\r?\n/).slice(1)).toEqual(["pear"]);
});

test("the grid selects the displayed row after another view searches", async ({ page }) => {
  const { left, right } = await searchBothViews(page);
  const pear = left.getByLabel("Select row");
  await pear.check();
  await expect(page.getByText("Selected fruit is pear", { exact: true })).toBeVisible();
  await expect(right.getByLabel("Select row").first()).not.toBeChecked();
  await pear.uncheck();
  await expect(page.getByText("Selected fruit is none", { exact: true })).toBeVisible();
});

test("Explore shares the selected source row across filtered views", async ({ page }) => {
  const { left, right } = await searchBothViews(page);
  await left.getByRole("button", { name: "Explore", exact: true }).click();
  const select = page.getByRole("checkbox", { name: "Select", exact: true });
  const write = page.waitForResponse((res) =>
    res.request().method() === "PATCH" && res.url().includes("/models/"),
  );
  await select.click();
  const response = await write;
  expect(response.status()).toBe(200);
  expect(response.request().postDataJSON()).toEqual({ state: { value: ["1"] } });
  await expect(page.getByText("Selected fruit is pear", { exact: true })).toBeVisible();
  await expect(left.getByLabel("Select row")).toBeChecked();
  await expect(select).toBeChecked();
  await expect(right.getByLabel("Select row").first()).not.toBeChecked();
  await right.getByPlaceholder("Search...").clear();
  await expect(right.getByLabel("Select row").nth(1)).toBeChecked();
  await expect(left.getByPlaceholder("Search...")).toHaveValue("pear");
  await right.getByLabel("Select row").nth(1).click();
  await expect(left.getByLabel("Select row")).not.toBeChecked();
  await expect(select).not.toBeChecked();
  await expect(page.getByText("Selected fruit is none", { exact: true })).toBeVisible();
});
