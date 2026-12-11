/* Copyright 2026 Marimo. All rights reserved. */

import { type NotebookKind, notebookEventNames } from "../kinds.ts";
import type * as Protocol from "../protocol.ts";
import { Events, type EventsOptions } from "../transport/events.ts";
import type { NotebookTransport } from "../transport/frame.ts";
import type { StreamEvent } from "../transport/stream.ts";

/** An event delivered for the requested notebook kinds, plus ready and reset. */
export type NotebookStreamEvent<K extends string = NotebookKind> = StreamEvent<
  K,
  Protocol.NotebookStreamEventOutput
>;

/** How a notebook stream reaches its host and what it follows. */
export interface NotebookEventsOptions<
  K extends string = NotebookKind,
> extends EventsOptions<K> {
  /** Follow one run. A custom transport filters its own requests. */
  readonly runId?: Protocol.Run["id"];
}

/**
 * A notebook stream, followed across reconnects.
 *
 * Starts with a snapshot ending in `ready`, then delivers changes. A dropped
 * connection resumes from its cursor. On `reset`, discard accumulated state
 * before applying the fresh snapshot. A custom transport may replace SSE.
 */
export class NotebookEvents<
  const K extends string = NotebookKind,
> extends Events<K, Protocol.NotebookStreamEventOutput> {
  public constructor(
    source: string | URL | NotebookTransport,
    init: NotebookEventsOptions<K> = {},
  ) {
    if (typeof source !== "function" && init.runId !== undefined) {
      source = new URL(source);
      source.searchParams.set("run_id", init.runId);
    }
    super(source, init, notebookEventNames);
  }
}
