/* Copyright 2026 Marimo. All rights reserved. */

import { createServer } from "node:http";
import { expect, type Page, type Request, test } from "@playwright/test";
import { getAppUrl } from "../playwright.config";

const appUrl = getAppUrl("output.py//run");

async function controlPage(page: Page) {
  await page.goto(`${appUrl}/`);
  await page.evaluate(async (url) => {
    await navigator.serviceWorker.register(url);
    await navigator.serviceWorker.ready;
  }, `${appUrl}/public-files-sw.js`);
  await page.reload();
  await page.waitForFunction(() => navigator.serviceWorker.controller);
}

test("does not rewrite an image on another origin whose path contains public", async ({
  page,
}) => {
  const received: Array<{
    method: string | undefined;
    notebookId: string | string[] | undefined;
  }> = [];
  const server = createServer((request, response) => {
    received.push({
      method: request.method,
      notebookId: request.headers["x-notebook-id"],
    });
    response.writeHead(request.method === "OPTIONS" ? 403 : 200, {
      "Content-Type": "image/svg+xml",
      "Cross-Origin-Resource-Policy": "cross-origin",
    });
    response.end(
      '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16"/>',
    );
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  try {
    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Expected a TCP address");
    }
    await controlPage(page);
    const loaded = await page.evaluate(async (url) => {
      const image = new Image();
      image.src = url;
      document.body.append(image);
      try {
        await image.decode();
        return true;
      } catch {
        return false;
      }
    }, `http://127.0.0.1:${address.port}/public/logo.svg`);

    expect({ loaded, received }).toEqual({
      loaded: true,
      received: [{ method: "GET", notebookId: undefined }],
    });
  } finally {
    await new Promise<void>((resolve, reject) => {
      server.close((error) => (error ? reject(error) : resolve()));
    });
  }
});

for (const path of [
  "/assets/public/logo.svg",
  "/public-files-sw.js?asset=/public/logo.svg",
  "/publicity/logo.svg",
]) {
  test(`does not intercept unrelated path ${path}`, async ({
    page,
    context,
  }) => {
    await controlPage(page);
    const rewritten: Request[] = [];
    context.on("request", (request) => {
      if (request.serviceWorker()) {
        rewritten.push(request);
      }
    });

    await page.evaluate(async (url) => {
      await fetch(url);
    }, `${appUrl}${path}`);

    expect(rewritten).toEqual([]);
  });
}

test("adds the notebook id to the public route under a base URL", async ({
  page,
  context,
}) => {
  await controlPage(page);
  const rewrittenRequest = context.waitForEvent("request", {
    predicate: (request) => Boolean(request.serviceWorker()),
  });

  await page.evaluate(async (url) => {
    await fetch(url);
  }, `${appUrl}/public/missing.svg`);

  const request = await rewrittenRequest;
  expect(await request.headerValue("X-Notebook-Id")).toBeTruthy();
});
