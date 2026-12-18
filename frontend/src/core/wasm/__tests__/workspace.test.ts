/* Copyright 2026 Marimo. All rights reserved. */

import type { PyodideInterface } from "pyodide";
import { expect, it, vi } from "vitest";
import { Deferred } from "@/utils/Deferred";
import { partial } from "@/__mocks__/partial";
import type { MountWorkspace } from "../host";
import { mountHostedNotebook } from "../worker/workspace";

function runtime() {
  const FS = partial<PyodideInterface["FS"]>(
    {
      mkdirTree: vi.fn(),
      chdir: vi.fn(),
      writeFile: vi.fn(),
    },
    "fs",
  );
  return partial<PyodideInterface>({ FS }, "pyodide");
}

const initial = { filename: "src/report.py", contents: "x = 1" };

it("keeps a sibling notebook.py intact and only acknowledges accepted workspace captures", async () => {
  const pyodide = runtime();
  const dirty = vi.fn();
  const files = {
    capture: vi.fn(() => ["modified"]),
    snapshot: vi.fn(() => ["full"]),
    acknowledge: vi.fn(),
  };
  const mount = vi.fn<MountWorkspace>().mockResolvedValue(files);
  const session = await mountHostedNotebook(
    pyodide,
    { ...initial, workspace: ["input"] },
    mount,
    dirty,
  );
  const [{ markDirty, data }] = mount.mock.calls[0];
  expect(data).toEqual(["input"]);
  expect(pyodide.FS.writeFile).toHaveBeenCalledExactlyOnceWith(
    "/marimo/src/report.py",
    initial.contents,
  );

  markDirty();
  const write = vi.fn().mockRejectedValueOnce(new Error("conflict"));
  await expect(session.persist("edited", write)).rejects.toThrow("conflict");
  expect(files.acknowledge).not.toHaveBeenCalled();
  expect(session.snapshot("local")).toEqual({
    ...initial,
    contents: "local",
    workspace: ["full"],
  });
  expect(files.capture).toHaveBeenCalledOnce();

  const accepted = new Deferred<void>();
  write.mockReturnValueOnce(accepted.promise);
  const saving = session.persist("edited", write);
  expect(write).toHaveBeenLastCalledWith({
    ...initial,
    contents: "edited",
    workspace: ["modified"],
  });
  markDirty();
  accepted.resolve();
  await saving;
  expect(files.acknowledge).toHaveBeenCalledOnce();
  expect(dirty.mock.calls).toEqual([[true], [true]]);
  await session.persist("latest", write);
  expect(dirty).toHaveBeenLastCalledWith(false);
  expect(files.acknowledge).toHaveBeenCalledTimes(2);
});

it("saves a notebook without a workspace or a filesystem adapter", async () => {
  const session = await mountHostedNotebook(
    runtime(),
    initial,
    undefined,
    vi.fn(),
  );
  const write = vi.fn();
  await session.persist("edited", write);
  expect(write).toHaveBeenCalledExactlyOnceWith({
    ...initial,
    contents: "edited",
  });
  expect(session.snapshot("local")).toEqual({ ...initial, contents: "local" });
});

it("refuses a missing workspace adapter before running with incomplete files", async () => {
  const pyodide = runtime();
  await expect(
    mountHostedNotebook(
      pyodide,
      { ...initial, workspace: {} },
      undefined,
      vi.fn(),
    ),
  ).rejects.toThrow("cannot mount");
  expect(pyodide.FS.writeFile).not.toHaveBeenCalled();
});

it.each(["../outside.py", "/outside.py", "src/./bad.py", "src//bad.py"])(
  "rejects %s before mounting",
  async (filename) => {
    const mount = vi.fn();
    await expect(
      mountHostedNotebook(
        runtime(),
        { ...initial, filename, workspace: {} },
        mount,
        vi.fn(),
      ),
    ).rejects.toThrow("relative");
    expect(mount).not.toHaveBeenCalled();
  },
);
