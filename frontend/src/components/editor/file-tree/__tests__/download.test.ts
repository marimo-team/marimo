/* Copyright 2026 Marimo. All rights reserved. */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MockRequestClient } from "@/__mocks__/requests";
import { requestClientAtom } from "@/core/network/requests";
import { filenameAtom } from "@/core/saving/file-state";
import { store } from "@/core/state/jotai";
import { PyodideRouter } from "@/core/wasm/router";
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
    vi.spyOn(PyodideRouter, "getFilename").mockReturnValue(null);
    store.set(requestClientAtom, client);
    store.set(filenameAtom, "notebook.py");
    client.readCode.mockResolvedValue({ contents: "# current unsaved source" });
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
    vi.restoreAllMocks();
    store.set(requestClientAtom, null);
    store.set(filenameAtom, null);
  });

  it.each([
    ["notebook.py", "/marimo/notebook.py"],
    ["/marimo/notebook.py", "notebook.py"],
    ["lessons/example.py", "/marimo/lessons/example.py"],
    ["/marimo/renamed.py", "/marimo/renamed.py"],
    [null, "/marimo/notebook.py"],
  ])("downloads live source for notebook %s at %s", async (filename, path) => {
    store.set(filenameAtom, filename);

    await downloadFile(path, "download.py");

    expect(client.readCode).toHaveBeenCalledOnce();
    expect(client.sendFileDetails).not.toHaveBeenCalled();
    expect(downloadBlob).toHaveBeenCalledExactlyOnceWith(
      expect.any(Blob),
      "download.py",
    );
    expect(await downloadedContents()).toBe("# current unsaved source");
  });

  it("uses the notebook filename from the WASM URL when unset in state", async () => {
    store.set(filenameAtom, null);
    vi.mocked(PyodideRouter.getFilename).mockReturnValue("lesson.py");

    await downloadFile("/marimo/lesson.py", "lesson.py");

    expect(client.readCode).toHaveBeenCalledOnce();
    expect(client.sendFileDetails).not.toHaveBeenCalled();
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

  it("does not fall back to a saved file when reading current source fails", async () => {
    client.readCode.mockRejectedValueOnce(new Error("Document sync failed"));

    await expect(
      downloadFile("/marimo/notebook.py", "notebook.py"),
    ).rejects.toThrow("Document sync failed");

    expect(client.sendFileDetails).not.toHaveBeenCalled();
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
