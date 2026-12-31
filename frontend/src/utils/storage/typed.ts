/* Copyright 2026 Marimo. All rights reserved. */

import type { ZodType } from "zod";
import { filenameAtom } from "@/core/saving/file-state";
import { type JotaiStore, store } from "@/core/state/jotai";
import { Logger } from "../Logger";
import { availableStorage } from "./storage";

interface ITypedStorage<T> {
  get(key: string): T;
  set(key: string, value: T): void;
  remove(key: string): void;
}

export class TypedLocalStorage<T> implements ITypedStorage<T> {
  private defaultValue: T;
  private storage: Storage;

  public constructor(defaultValue: T, storage = availableStorage) {
    this.defaultValue = defaultValue;
    this.storage = storage;
  }

  public get(key: string): T {
    try {
      const item = this.storage.getItem(key);
      return item ? (JSON.parse(item) as T) : this.defaultValue;
    } catch {
      return this.defaultValue;
    }
  }

  public set(key: string, value: T) {
    this.storage.setItem(key, JSON.stringify(value));
  }

  public remove(key: string) {
    this.storage.removeItem(key);
  }
}

export class ZodLocalStorage<T> implements ITypedStorage<T> {
  private schema: ZodType<T>;
  protected getDefaultValue: () => T;
  private storage: Storage;

  public constructor(
    schema: ZodType<T>,
    getDefaultValue: () => T,
    storage = availableStorage,
  ) {
    this.schema = schema;
    this.getDefaultValue = getDefaultValue;
    this.storage = storage;
  }

  public get(key: string): T {
    try {
      const item = this.storage.getItem(key);
      if (item == null) {
        return this.getDefaultValue();
      }
      const result = this.schema.safeParse(JSON.parse(item));
      if (!result.success) {
        Logger.warn("Error parsing zod local storage", result.error);
        return this.getDefaultValue();
      }
      return result.data;
    } catch (error) {
      Logger.warn("Error getting zod local storage", error);
      return this.getDefaultValue();
    }
  }

  public set(key: string, value: T) {
    this.storage.setItem(key, JSON.stringify(value));
  }

  public remove(key: string) {
    this.storage.removeItem(key);
  }

  protected has(key: string): boolean {
    return this.storage.getItem(key) !== null;
  }
}

export interface NotebookScopedLocalStorageOptions {
  /**
   * Jotai store used to read and subscribe to `filenameAtom`.
   * Defaults to the global store; pass `null` to skip subscribing when
   * callers pass explicit filenames via `*ForFilename` methods.
   */
  store?: JotaiStore | null;
  /**
   * When true, reads return the default value and writes/removals are no-ops
   * while the filename is `null` (unnamed notebook).
   */
  requireFilename?: boolean;
  /**
   * Optional callback invoked after `filenameAtom` changes and any rename
   * migration has completed.
   */
  onFilenameChange?: (
    newFilename: string | null,
    previousFilename: string | null,
  ) => void;
}

/**
 * A ZodLocalStorage that is scoped to the current notebook filename.
 * Useful for storing notebook-specific settings, such as column widths.
 */
export class NotebookScopedLocalStorage<T> extends ZodLocalStorage<T> {
  private filename: string | null;
  private unsubscribeFromFilename: (() => void) | null;
  private requireFilename: boolean;
  private onFilenameChange?: (
    newFilename: string | null,
    previousFilename: string | null,
  ) => void;

  public constructor(
    key: string,
    schema: ZodType<T>,
    getDefaultValue: () => T,
    options?: NotebookScopedLocalStorageOptions,
  ) {
    const targetStore = options?.store === undefined ? store : options.store;
    const filename = targetStore ? targetStore.get(filenameAtom) : null;
    super(schema, getDefaultValue);
    this.filename = filename;
    this.requireFilename = options?.requireFilename ?? false;
    this.onFilenameChange = options?.onFilenameChange;

    if (targetStore) {
      try {
        this.unsubscribeFromFilename = targetStore.sub(filenameAtom, () => {
          const newFilename = targetStore.get(filenameAtom);
          this.handleFilenameChange(key, newFilename);
        });
      } catch {
        this.unsubscribeFromFilename = null;
      }
    } else {
      this.unsubscribeFromFilename = null;
    }
  }

  private resolveScopedKey(
    key: string,
    filename: string | null,
  ): string | null {
    if (this.requireFilename && !filename) {
      return null;
    }
    return this.createScopedKey(key, filename);
  }

  public getForFilename(key: string, filename: string | null): T {
    const scopedKey = this.resolveScopedKey(key, filename);
    if (scopedKey === null) {
      return this.getDefaultValue();
    }
    return super.get(scopedKey);
  }

  public setForFilename(key: string, filename: string | null, value: T): void {
    const scopedKey = this.resolveScopedKey(key, filename);
    if (scopedKey === null) {
      return;
    }
    super.set(scopedKey, value);
  }

  public removeForFilename(key: string, filename: string | null): void {
    const scopedKey = this.resolveScopedKey(key, filename);
    if (scopedKey === null) {
      return;
    }
    super.remove(scopedKey);
  }

  public override get(key: string) {
    return this.getForFilename(key, this.filename);
  }

  public override set(key: string, value: T) {
    this.setForFilename(key, this.filename, value);
  }

  public override remove(key: string) {
    this.removeForFilename(key, this.filename);
  }

  /**
   * @visibleForTesting
   */
  public createScopedKey(key: string, filename: string | null) {
    return filename ? `${key}:${filename}` : key;
  }

  private handleFilenameChange(key: string, newFilename: string | null) {
    const previousFilename = this.filename;
    if (newFilename === previousFilename) {
      return;
    }

    if (!this.requireFilename) {
      if (newFilename) {
        const currentValue = this.get(key);
        this.remove(key);

        // update filename before setting the value
        this.filename = newFilename;
        this.set(key, currentValue);
      }
      this.onFilenameChange?.(newFilename, previousFilename);
      return;
    }

    if (previousFilename !== null && newFilename !== null) {
      const previousKey = this.resolveScopedKey(key, previousFilename);
      const hasStoredValue = previousKey !== null && this.has(previousKey);
      const currentValue = hasStoredValue ? this.get(key) : undefined;
      this.remove(key);
      this.filename = newFilename;
      if (hasStoredValue && currentValue !== undefined) {
        this.set(key, currentValue);
      } else {
        this.remove(key);
      }
    } else {
      this.filename = newFilename;
    }

    this.onFilenameChange?.(newFilename, previousFilename);
  }

  // Used in testing. Can also call in cleanup functions
  public dispose() {
    if (this.unsubscribeFromFilename) {
      this.unsubscribeFromFilename();
      this.unsubscribeFromFilename = null;
    }
  }
}
