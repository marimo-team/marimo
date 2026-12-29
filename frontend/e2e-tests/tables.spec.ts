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
// The form and batch still send their values through the UI element registry.
const cloneTest = blockLegacyRequests(/\/api\/kernel\/function_call/);

async function openTables(page: Page, notebook: "tables.py" | "table_clones.py") {
  await page.goto(getAppUrl(notebook));
  await waitForMarimoApp(page);
  await pressShortcut(page, "global.runStale");
  const tables = page.locator("marimo-table:has(:visible)");
  await expect(tables).toHaveCount(2);
  return tables;
}

async function waitForTableCall(page: Page, name: keyof typeof Table.rpcs) {
  const response = await page.waitForResponse((res) =>
    new URL(res.url()).pathname.endsWith(`/calls/${name}`),
  );
  expect(response.status()).toBe(200);
  return response.request().postDataJSON();
}

async function searchBothViews(page: Page) {
  const tables = await openTables(page, "tables.py");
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

cloneTest("table clones search independently and submit through their parents", async ({ page }) => {
  const tables = await openTables(page, "table_clones.py");
  const form = tables.first();
  const batch = tables.last();
  const searchPaths = new Set<string>();
  for (const [index, fruit] of ["pear", "peach"].entries()) {
    const search = page.waitForResponse((res) =>
      new URL(res.url()).pathname.endsWith("/calls/search"),
    );
    const table = tables.nth(index);
    await table.getByPlaceholder("Search...").fill(fruit);
    const response = await search;
    expect(response.status()).toBe(200);
    await expect(table.getByLabel("Select row")).toHaveCount(1);
    const id = await table.evaluate((node) => node.parentElement?.dataset.modelId);
    const path = new URL(response.url()).pathname;
    expect(path).toContain(`/models/${id}/calls/search`);
    searchPaths.add(path);
  }
  expect(searchPaths.size).toBe(2);
  await form.getByLabel("Select row").click();
  await batch.getByLabel("Select row").click();
  await expect(page.getByText("Batch fruit: peach", { exact: true })).toBeVisible();
  await expect(page.getByText("Submitted fruit: none", { exact: true })).toBeVisible();
  await page.getByTestId("marimo-plugin-form-submit-button").click();
  await expect(page.getByText("Submitted fruit: pear", { exact: true })).toBeVisible();
  await page.getByTestId("marimo-plugin-form-clear-button").click();
  await expect(form.getByLabel("Select row")).not.toBeChecked();
  await expect(batch.getByLabel("Select row")).toBeChecked();
});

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
