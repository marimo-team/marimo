/* Copyright 2026 Marimo. All rights reserved. */

import React from "react";
import { toast } from "@/components/ui/use-toast";
import { type CellId, CellOutputId } from "@/core/cells/ids";
import { getRequestClient } from "@/core/network/requests";
import type { ExportedFile } from "@/core/network/types";
import { mountDeferredElements } from "@/plugins/core/lazy-mount";
import { Filenames } from "@/utils/filenames";
import { prettyError } from "./errors";
import { toPng } from "./html-to-image";
import { captureExternalIframes } from "./iframe";
import { Logger } from "./Logger";
import { ProgressState } from "./progress";
import { ToastProgress } from "./toast-progress";
import { asURL } from "./url";

const FINISH_TOAST_DURATION_MS = 1200;
type ToastConfig = Omit<Parameters<typeof toast>[0], "id">;

/**
 * Show a loading toast while an async operation is in progress.
 * Automatically dismisses the toast when the operation completes or fails.
 */
export async function withLoadingToast<T>(
  title: string,
  fn: (progress: ProgressState) => Promise<T>,
  onFinish?: ToastConfig,
): Promise<T> {
  const progress = ProgressState.indeterminate();
  const loadingToast = toast({
    title,
    description: React.createElement(ToastProgress, { progress }),
    duration: Infinity,
  });
  try {
    const result = await fn(progress);
    if (onFinish) {
      loadingToast.update({
        duration: FINISH_TOAST_DURATION_MS,
        description: undefined,
        ...onFinish,
      });
    } else {
      loadingToast.dismiss();
    }
    return result;
  } catch (error) {
    loadingToast.dismiss();
    throw error;
  }
}

function findElementForCell(cellId: CellId): HTMLElement | undefined {
  const element = document.getElementById(CellOutputId.create(cellId));
  if (!element) {
    Logger.error(`Output element not found for cell ${cellId}`);
    return;
  }
  return element;
}

const THRESHOLD_TIME_MS = 500;
const HIDE_SCROLLBAR_STYLES = `
  * { scrollbar-width: none; -ms-overflow-style: none; }
  *::-webkit-scrollbar { display: none; }
`;

/**
 * Capture a cell output as a PNG data URL.
 *
 * @param cellId - The ID of the cell to capture
 * @returns The PNG as a data URL, or undefined if the cell element wasn't found
 */
export async function getImageDataUrlForCell(
  cellId: CellId,
  { requireVegaReady = false } = {},
): Promise<string | undefined> {
  const element = findElementForCell(cellId);
  if (!element) {
    return;
  }

  await mountDeferredElements(element);
  if (
    element.querySelector(".marimo-lazy-placeholder") ||
    (requireVegaReady && !element.querySelector("[data-marimo-vega-ready]"))
  ) {
    return;
  }

  // TODO: This doesn't handle external iframes + normal elements together (eg. in vstack).
  // It will return the iframe only
  const externalIframeDataUrl = await captureExternalIframes(element);
  if (externalIframeDataUrl) {
    return externalIframeDataUrl;
  }

  const startTime = Date.now();
  const dataUrl = await toPng(element, {
    extraStyleContent: HIDE_SCROLLBAR_STYLES,
    // Add these styles so the element output is not clipped
    // Width can be clipped since pdf has limited width
    style: {
      maxHeight: "none",
      overflow: "visible",
    },
    height: element.scrollHeight,
  });
  const timeTaken = Date.now() - startTime;
  if (timeTaken > THRESHOLD_TIME_MS) {
    Logger.debug(
      "toPng operation for element",
      element,
      `took ${timeTaken} ms (exceeds threshold)`,
    );
  }
  return dataUrl;
}

/**
 * Download a cell output as a PNG image file.
 */
export async function downloadCellOutputAsImage(
  cellId: CellId,
  filename: string,
) {
  try {
    const dataUrl = await getImageDataUrlForCell(cellId);
    if (!dataUrl) {
      throw new Error("Failed to get image data URL");
    }
    downloadByURL(dataUrl, Filenames.toPNG(filename));
  } catch (error) {
    toast({
      title: "Failed to download PNG",
      description: prettyError(error),
      variant: "danger",
    });
  }
}

export const ADD_PRINTING_CLASS = (): (() => void) => {
  document.body.classList.add("printing");
  return () => {
    document.body.classList.remove("printing");
  };
};

export async function downloadHTMLAsImage(opts: {
  element: HTMLElement;
  filename: string;
  prepare?: (element: HTMLElement) => () => void;
}): Promise<boolean> {
  const { element, filename, prepare } = opts;

  // Capture current scroll position
  const appEl = document.getElementById("App");
  const currentScrollY = appEl?.scrollTop ?? 0;

  let cleanup: (() => void) | undefined;
  if (prepare) {
    cleanup = prepare(element);
  }

  try {
    // Get screenshot
    const dataUrl = await toPng(element);
    downloadByURL(dataUrl, Filenames.toPNG(filename));
    return true;
  } catch (error) {
    Logger.error("Error downloading as PNG", error);
    toast({
      title: "Failed to download as PNG",
      description: prettyError(error),
      variant: "danger",
    });
    return false;
  } finally {
    cleanup?.();
    if (document.body.classList.contains("printing")) {
      document.body.classList.remove("printing");
    }
    // Restore scroll position
    requestAnimationFrame(() => {
      appEl?.scrollTo(0, currentScrollY);
    });
  }
}

// mo.download supports arbitrary file formats, so a MIME allowlist is too restrictive.
const NON_DOWNLOAD_DATA_TYPES = new Set([
  "text/html",
  "text/xml",
  "application/xml",
  "text/jscript",
  "text/livescript",
  "text/vbscript",
]);

export function isDownloadUrl(url: unknown): url is string {
  if (typeof url !== "string" || !url.trim()) {
    return false;
  }
  try {
    const parsed = asURL(url);
    switch (parsed.protocol) {
      case "http:":
      case "https:":
      case "blob:":
        return true;
      case "data:": {
        const comma = parsed.pathname.indexOf(",");
        if (comma === -1) {
          return false;
        }
        const mimeType = parsed.pathname
          .slice(0, comma)
          .split(";", 1)[0]
          .trim()
          .toLowerCase();
        // An omitted MIME type defaults to text/plain.
        if (!mimeType) {
          return true;
        }
        return (
          /^[\w!#$%&'*+.^`|~-]+\/[\w!#$%&'*+.^`|~-]+$/.test(mimeType) &&
          !NON_DOWNLOAD_DATA_TYPES.has(mimeType) &&
          // Include versioned and x- aliases without enumerating each version.
          !/^(?:text|application)\/(?:x-)?(?:java|ecma)script(?:\d+(?:\.\d+)*)?$/.test(
            mimeType,
          ) &&
          !mimeType.endsWith("+xml")
        );
      }
      default:
        return false;
    }
  } catch {
    return false;
  }
}

export function downloadByURL(url: string, filename?: string) {
  if (!isDownloadUrl(url)) {
    throw new Error("Unsupported download URL");
  }
  const a = document.createElement("a");
  a.href = url;
  a.download = filename ?? "";
  try {
    a.click();
  } finally {
    a.remove();
  }
}

export function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  try {
    downloadByURL(url, filename);
  } finally {
    URL.revokeObjectURL(url);
  }
}

export function downloadExportedFile({
  contents,
  filename,
  mediaType,
}: ExportedFile) {
  downloadBlob(new Blob([contents], { type: mediaType }), filename);
}

export type PDFExportPreset = "document" | "slides";

/**
 * Download the current notebook as a PDF file.
 *
 * WebPDF only requires Chromium to be installed.
 * Standard PDF requires Pandoc & TeX (~few GBs) but is of higher quality.
 */
export async function downloadAsPDF(opts: {
  webpdf: boolean;
  preset?: PDFExportPreset;
  includeInputs?: boolean;
  includeOutputs?: boolean;
}) {
  const client = getRequestClient();
  const {
    webpdf,
    preset = "document",
    includeInputs = true,
    includeOutputs = true,
  } = opts;

  try {
    const exportedFile = await client.exportAsPDF({
      webpdf,
      preset,
      includeInputs,
      includeOutputs,
    });

    downloadExportedFile(exportedFile);
  } catch (error) {
    toast({
      title: "Failed to download",
      description: prettyError(error),
      variant: "danger",
    });
    throw error;
  }
}
