/* Copyright 2026 Marimo. All rights reserved. */

import { spawn } from "node:child_process";
import { once } from "node:events";
import { copyFile, mkdtemp, rm } from "node:fs/promises";
import { createServer } from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";
import { getAppUrl } from "../playwright.config";
import { maybeRestartKernel, takeScreenshot } from "./helper";

const _filename = fileURLToPath(import.meta.url);

async function getFreePort(): Promise<number> {
  const listener = createServer().listen(0, "127.0.0.1");
  await once(listener, "listening");
  const address = listener.address();
  listener.close();
  await once(listener, "close");
  if (address === null || typeof address === "string") {
    throw new Error("Could not allocate a port for the shutdown test");
  }
  return address.port;
}

const shutdownTest = test.extend<{ shutdownUrl: string }>({
  shutdownUrl: async ({}, use) => {
    const source = new URL("./py/shutdown.py", import.meta.url);
    // Keep the copy under the same project configuration as the source.
    const directory = await mkdtemp(fileURLToPath(new URL(".shutdown-", source)));
    try {
      const notebook = path.join(directory, "shutdown.py");
      await copyFile(source, notebook);
      const port = await getFreePort();
      const url = `http://127.0.0.1:${port}`;

      // uv and marimo run in separate processes, so own the whole group.
      const server = spawn(
        "uv",
        [
          "run",
          "marimo",
          "-q",
          "edit",
          notebook,
          "--host",
          "127.0.0.1",
          "--port",
          String(port),
          "--headless",
          "--no-token",
        ],
        { detached: true, stdio: ["ignore", "inherit", "inherit"] },
      );
      await once(server, "spawn");
      try {
        await expect
          .poll(async () => {
            if (server.exitCode !== null || server.signalCode !== null) {
              throw new Error(
                `Shutdown test server exited before it was ready (${server.exitCode ?? server.signalCode})`,
              );
            }
            const response = await fetch(`${url}/health`, {
              signal: AbortSignal.timeout(1000),
            }).catch(() => undefined);
            return response?.status;
          }, { timeout: 10_000 })
          .toBe(200);
        await use(url);
      } finally {
        const exited =
          server.exitCode === null && server.signalCode === null
            ? once(server, "exit")
            : undefined;
        const { pid } = server;
        if (pid !== undefined) {
          try {
            process.kill(-pid, "SIGKILL");
          } catch (error) {
            if (!(error instanceof Error && "code" in error && error.code === "ESRCH")) {
              throw error;
            }
          }
        }
        await exited;
      }
    } finally {
      await rm(directory, { recursive: true, force: true });
    }
  },
});

test("can resume a session", async ({ page }) => {
  const appUrl = getAppUrl("shutdown.py");
  await page.goto(appUrl);
  await maybeRestartKernel(page);

  await expect(page.getByText("'None'", { exact: true })).toBeVisible();
  await page.getByTestId("marimo-plugin-text-input").fill("12345");
  await page.getByTestId("marimo-plugin-form-submit-button").click();

  const secondCell = page.locator(".marimo-cell").nth(1);
  await expect(
    secondCell.getByText("'12345'", { exact: true }),
  ).toBeVisible({ timeout: 15_000 });
  await expect(
    secondCell.getByText("54321", { exact: true }),
  ).toBeVisible({ timeout: 15_000 });

  // Refresh the page
  await page.reload();

  await expect(
    page.getByText("You have reconnected to an existing session."),
  ).toBeVisible();
  await expect(
    secondCell.getByText("'12345'", { exact: true }),
  ).toBeVisible({ timeout: 15_000 });
  await expect(
    secondCell.getByText("54321", { exact: true }),
  ).toBeVisible({ timeout: 15_000 });
});

test("restart kernel", async ({ page }) => {
  const appUrl = getAppUrl("shutdown.py");
  await page.goto(appUrl);

  // Wait for page to be fully loaded
  await page.waitForLoadState("networkidle");

  await page.getByTestId("notebook-menu-dropdown").click();
  // Wait for dropdown to be visible and stable
  await page.waitForTimeout(100);

  const restartButton = page.getByRole("menuitem", { name: "Restart kernel" });
  await restartButton.waitFor({ state: "visible" });
  await restartButton.click();

  const confirmButton = page.getByRole("button", { name: "Confirm Restart" });
  await confirmButton.waitFor({ state: "visible" });
  await confirmButton.click();

  await expect(page.getByText("'None'", { exact: true })).toBeVisible();
});

shutdownTest("shutdown shows disconnected text", async ({ page, shutdownUrl }) => {
  await page.goto(shutdownUrl);

  // make changes without saving
  await page
    .getByRole("textbox")
    .filter({ hasText: "import marimo" })
    .locator("div")
    .nth(1)
    .fill("1234");

  // shutdown and confirm
  await page.getByRole("button", { name: "Shutdown" }).click();
  await page.getByRole("button", { name: "Confirm Shutdown" }).click();

  // kernel disconnected message to be on the page
  await expect(page.getByText("kernel not found")).toBeVisible();

  await page.getByRole("button", { name: "Save" }).click();
  await expect(page.getByText("Download unsaved changes?")).toHaveCount(1);

  await takeScreenshot(page, _filename);
});
