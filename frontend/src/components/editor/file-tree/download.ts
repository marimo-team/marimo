/* Copyright 2026 Marimo. All rights reserved. */

import { getRequestClient } from "@/core/network/requests";
import { getRuntimeManager } from "@/core/runtime/config";
import { filenameAtom } from "@/core/saving/file-state";
import { store } from "@/core/state/jotai";
import { PyodideRouter } from "@/core/wasm/router";
import { isWasm } from "@/core/wasm/utils";
import { WasmFileSystem } from "@/core/wasm/worker/fs";
import { deserializeBlob } from "@/utils/blob";
import { downloadBlob, downloadByURL } from "@/utils/download";
import { type Base64String, base64ToDataURL } from "@/utils/json/base64";
import { toAbsolutePath } from "@/utils/pathUtils";

/**
 * Download a workspace file by path.
 *
 * Over HTTP this navigates to a streaming download endpoint, so the
 * browser's download manager handles the transfer and no file contents
 * are buffered in memory. In WASM there is no HTTP server to stream
 * from; contents come over the pyodide bridge as base64 and are saved
 * via a Blob.
 */
export async function downloadFile(path: string, name: string): Promise<void> {
  if (!isWasm()) {
    const url = getRuntimeManager().formatNavigableHttpURL(
      "api/files/download",
      new URLSearchParams({ path }),
    );
    downloadByURL(url.toString(), name);
    return;
  }

  const client = getRequestClient();
  const filename =
    store.get(filenameAtom) ??
    PyodideRouter.getFilename() ??
    WasmFileSystem.NOTEBOOK_FILENAME;
  if (
    toAbsolutePath(path, WasmFileSystem.HOME_DIR) ===
    toAbsolutePath(filename, WasmFileSystem.HOME_DIR)
  ) {
    const { contents } = await client.readCode();
    downloadBlob(new Blob([contents], { type: "text/plain" }), name);
    return;
  }

  const details = await client.sendFileDetails({ path });
  if (details.isBase64 && details.contents) {
    const blob = deserializeBlob(
      base64ToDataURL(
        details.contents as Base64String,
        details.mimeType || "application/octet-stream",
      ),
    );
    downloadBlob(blob, name);
  } else {
    downloadBlob(
      new Blob([details.contents || ""], {
        type: details.mimeType || "application/octet-stream",
      }),
      name,
    );
  }
}
