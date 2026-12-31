/* Copyright 2026 Marimo. All rights reserved. */

import { createStore } from "jotai";
import { afterEach, describe, expect, it } from "vitest";
import { z } from "zod";
import { TestUtils } from "@/__tests__/test-helpers";
import { filenameAtom } from "@/core/saving/file-state";
import { store } from "@/core/state/jotai";
import { NotebookScopedLocalStorage } from "../storage/typed";

describe("NotebookScopedLocalStorage", () => {
  const schema = z.object({
    name: z.string(),
    age: z.number(),
  });

  const getDefaultValue = () => ({
    name: "John Doe",
    age: 30,
  });

  let storage: NotebookScopedLocalStorage<{
    name: string;
    age: number;
  }> | null;

  afterEach(() => {
    // Remove the storage after each test
    if (storage) {
      storage.dispose(); // Make sure to dispose the subscription
      storage.remove(KEY);
      storage = null;
    }
    // Reset atoms
    store.set(filenameAtom, null);
  });

  const KEY = "test";

  it("should initialize with the default value", () => {
    storage = new NotebookScopedLocalStorage(KEY, schema, getDefaultValue);
    expect(storage?.get(KEY)).toEqual(getDefaultValue());
  });

  it("should return default value after remove is called", () => {
    storage = new NotebookScopedLocalStorage(KEY, schema, getDefaultValue);
    // Set a custom value first
    storage.set(KEY, { name: "Jane Doe", age: 25 });
    expect(storage.get(KEY)).toEqual({ name: "Jane Doe", age: 25 });

    // Remove should clear the storage and return default value
    storage.remove(KEY);
    expect(storage.get(KEY)).toEqual(getDefaultValue());
  });

  it("should scope storage to filename when filename is set", async () => {
    // Set initial filename
    store.set(filenameAtom, "notebook.py");

    // Create storage with filename
    storage = new NotebookScopedLocalStorage(KEY, schema, getDefaultValue);
    expect(storage.createScopedKey(KEY, "notebook.py")).toEqual(
      "test:notebook.py",
    );

    // Set a value
    storage.set(KEY, { name: "Jane Doe", age: 25 });
    expect(storage.get(KEY)).toEqual({ name: "Jane Doe", age: 25 });

    // Change filename and verify key updates
    store.set(filenameAtom, "other.py");
    // Force a small delay to allow the subscription to process
    await TestUtils.nextTick();

    expect(storage.createScopedKey(KEY, "other.py")).toEqual("test:other.py");
    expect(storage.get(KEY)).toEqual({ name: "Jane Doe", age: 25 });
  });

  it("supports custom store and requireFilename safe null no-op", () => {
    const customStore = createStore();
    window.localStorage.setItem(
      `${KEY}:existing.py`,
      JSON.stringify({ name: "Existing", age: 40 }),
    );
    window.localStorage.setItem(
      `${KEY}:stale.py`,
      JSON.stringify({ name: "Stale", age: 99 }),
    );

    storage = new NotebookScopedLocalStorage(KEY, schema, getDefaultValue, {
      store: customStore,
      requireFilename: true,
    });

    // When filename is null, reads return default and writes/removes are no-ops
    expect(storage.get(KEY)).toEqual(getDefaultValue());
    storage.set(KEY, { name: "Ignored", age: 1 });
    expect(window.localStorage.getItem(KEY)).toBeNull();

    // Naming from null does not overwrite existing.py
    customStore.set(filenameAtom, "existing.py");
    expect(storage.get(KEY)).toEqual({ name: "Existing", age: 40 });

    // Renaming migrates stored value and clears previous key
    customStore.set(filenameAtom, "renamed.py");
    expect(window.localStorage.getItem(`${KEY}:existing.py`)).toBeNull();
    expect(storage.get(KEY)).toEqual({ name: "Existing", age: 40 });

    // Removing and renaming clears stale target key
    storage.remove(KEY);
    customStore.set(filenameAtom, "stale.py");
    expect(window.localStorage.getItem(`${KEY}:stale.py`)).toBeNull();

    // Clearing filename returns to safe no-op without deleting stored data
    storage.set(KEY, { name: "Saved", age: 50 });
    customStore.set(filenameAtom, null);
    expect(storage.get(KEY)).toEqual(getDefaultValue());
    expect(window.localStorage.getItem(`${KEY}:stale.py`)).not.toBeNull();
  });
});
