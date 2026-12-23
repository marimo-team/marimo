/* Copyright 2026 Marimo. All rights reserved. */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MockRequestClient } from "@/__mocks__/requests";
import { requestClientAtom } from "@/core/network/requests";
import { store } from "@/core/state/jotai";
import { isWasm } from "@/core/wasm/utils";
import { downloadBlob, downloadByURL } from "@/utils/download";
import { downloadFile } from "../download";

vi.mock("@/core/wasm/utils", () => ({ isWasm: vi.fn(() => true) }));
vi.mock("@/utils/download", () => ({
  downloadBlob: vi.fn(),
  downloadByURL: vi.fn(),
}));
vi.mock("@/core/runtime/config", () => ({
  getRuntimeManager: () => ({
    formatNavigableHttpURL: (path: string, params: URLSearchParams) =>
      new URL(`${path}?${params}`, "https://marimo.test/"),
  }),
}));

async function downloadedContents(): Promise<string | ArrayBuffer | null> {
  const [blob] = vi.mocked(downloadBlob).mock.calls[0];
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsText(blob);
  });
}

describe("downloadFile", () => {
  const client = MockRequestClient.create();

  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(isWasm).mockReturnValue(true);
    store.set(requestClientAtom, client);
    client.sendFileDetails.mockResolvedValue({
      file: {
        id: "file",
        path: "/marimo/data.txt",
        name: "data.txt",
        isDirectory: false,
        isMarimoFile: false,
      },
      contents: "",
      mimeType: "text/plain",
      isBase64: false,
    });
  });

  afterEach(() => {
    store.set(requestClientAtom, null);
  });

  it("downloads current notebook contents through the file-details API", async () => {
    const details = await client.sendFileDetails({
      path: "/marimo/notebook.py",
    });
    client.sendFileDetails.mockClear();
    client.sendFileDetails.mockResolvedValue({
      ...details,
      contents: "# current unsaved source",
    });

    await downloadFile("/marimo/notebook.py", "download.py");

    expect(client.sendFileDetails).toHaveBeenCalledExactlyOnceWith({
      path: "/marimo/notebook.py",
    });
    expect(client.readCode).not.toHaveBeenCalled();
    expect(downloadBlob).toHaveBeenCalledExactlyOnceWith(
      expect.any(Blob),
      "download.py",
    );
    expect(await downloadedContents()).toBe("# current unsaved source");
  });

  it.each(["/marimo/other/notebook.py", "/marimo/data.txt"])(
    "downloads filesystem contents for %s",
    async (path) => {
      await downloadFile(path, "download");

      expect(client.readCode).not.toHaveBeenCalled();
      expect(client.sendFileDetails).toHaveBeenCalledExactlyOnceWith({ path });
      expect(await downloadedContents()).toBe("");
    },
  );

  it("preserves base64 downloads for other files", async () => {
    const details = await client.sendFileDetails({ path: "/marimo/data.txt" });
    client.sendFileDetails.mockClear();
    client.sendFileDetails.mockResolvedValue({
      ...details,
      contents: btoa("file contents"),
      isBase64: true,
      mimeType: "application/octet-stream",
    });

    await downloadFile("/marimo/data.bin", "data.bin");

    expect(client.readCode).not.toHaveBeenCalled();
    expect(await downloadedContents()).toBe("file contents");
  });

  it("does not download an empty file if fetching contents fails", async () => {
    client.sendFileDetails.mockRejectedValueOnce(
      new Error("Document sync failed"),
    );

    await expect(
      downloadFile("/marimo/notebook.py", "notebook.py"),
    ).rejects.toThrow("Document sync failed");

    expect(downloadBlob).not.toHaveBeenCalled();
  });

  it("keeps server downloads on the streaming endpoint", async () => {
    vi.mocked(isWasm).mockReturnValue(false);

    await downloadFile("/marimo/notebook.py", "notebook.py");

    expect(downloadByURL).toHaveBeenCalledExactlyOnceWith(
      "https://marimo.test/api/files/download?path=%2Fmarimo%2Fnotebook.py",
      "notebook.py",
    );
    expect(client.readCode).not.toHaveBeenCalled();
    expect(client.sendFileDetails).not.toHaveBeenCalled();
    expect(downloadBlob).not.toHaveBeenCalled();
  });
});
