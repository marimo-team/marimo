/* Copyright 2026 Marimo. All rights reserved. */

import type { NotebookClient } from "@marimo-team/client";
import type { CellOutput } from "@marimo-team/client/protocol";
import { dequal as isEqual } from "dequal";
import {
  createStaticNotebookBackend,
  type StaticNotebookSnapshot,
} from "../transports/static";

interface LiveNotebook {
  /** Stable identity supplied by the embedder, across a frame or session change. */
  readonly notebookKey: string;
  readonly cells: ReadonlyMap<string, CellOutput>;
  readonly client: Pick<NotebookClient, "run">;
}

interface PreviewHost {
  readonly notebookKey: string;
  readonly signal: AbortSignal;
  /** Completes after admission, the live document, and the runtime are ready. */
  open(signal: AbortSignal): Promise<LiveNotebook>;
}

export function createDeferredPreview(
  snapshot: StaticNotebookSnapshot,
  host: PreviewHost,
) {
  const { signal } = host;
  let opening: Promise<LiveNotebook> | undefined;
  const unconfirmed = new Set<string>();
  const runs = new Map<string, ReturnType<NotebookClient["run"]>>();

  function activate() {
    signal.throwIfAborted();
    opening ??= Promise.resolve()
      .then(openNotebook)
      .catch((error: unknown) => {
        opening = undefined;
        throw error;
      });
    return opening;
  }

  async function openNotebook() {
    signal.throwIfAborted();
    const live = await host.open(signal);
    signal.throwIfAborted();
    if (live.notebookKey !== host.notebookKey) {
      throw new Error(
        "The active notebook changed. Open it again to run this cell.",
      );
    }
    return live;
  }

  async function runSavedCell(saved: CellOutput) {
    const live = await activate();
    signal.throwIfAborted();
    const cell = live.cells.get(saved.id);
    if (
      !cell ||
      cell.code !== saved.code ||
      cell.name !== saved.name ||
      !isEqual(cell.config, saved.config)
    ) {
      throw new Error(
        "The saved cell has changed. Review the live cell before running it.",
      );
    }
    // A retry after a lost reply would send a new request key and could execute the cell twice.
    unconfirmed.add(saved.id);
    const reply = await live.client.run({
      cells: [{ id: cell.id, etag: cell.etag }],
      signal,
    });
    if (reply.ok || (reply.status < 500 && reply.status !== 408)) {
      unconfirmed.delete(saved.id);
    }
    return reply;
  }

  return {
    backend: createStaticNotebookBackend(snapshot),
    activate,
    async runCell(id: string) {
      signal.throwIfAborted();
      const pending = runs.get(id);
      if (pending) {
        return pending;
      }
      if (unconfirmed.has(id)) {
        throw new Error(
          "The previous Run may have executed. Check the live editor before running it again.",
        );
      }
      const saved = snapshot.cells.find((cell) => cell.id === id);
      if (!saved || saved.code === null || saved.config.disabled) {
        throw new Error("This preview cell cannot run.");
      }
      const run = runSavedCell(saved).finally(() => runs.delete(id));
      runs.set(id, run);
      return run;
    },
  };
}
