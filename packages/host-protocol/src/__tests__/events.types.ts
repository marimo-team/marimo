/* Copyright 2026 Marimo. All rights reserved. */

import type { Effect, Stream } from "effect";
import type { HttpApiClient } from "effect/http-api";
import { expectTypeOf } from "vitest";
import { defineFeature } from "../experimental/defineFeature.ts";
import { derive } from "../model/Events.ts";
import type * as Host from "../Host.ts";
import type * as Notebook from "../Notebook.ts";
import * as S from "../Schemas.ts";
import type {
  Host as ExperimentalHost,
  Notebook as ExperimentalNotebook,
  Schemas as ExperimentalSchemas,
} from "../experimental.ts";

type StableClient = HttpApiClient.ForApi<typeof Host.Api>;
type ExperimentalClient = HttpApiClient.ForApi<typeof ExperimentalHost.Api>;

export function checkEventClients(
  stable: StableClient,
  experimental: ExperimentalClient,
) {
  const notebookId = S.NotebookId.make("n");
  const events = stable.Notebook.events({
    params: { notebookId },
    query: {},
    headers: {},
  });
  const extended = experimental.Notebook.events({
    params: { notebookId },
    query: {},
    headers: {},
  });
  const catalog = experimental.Host.events({ query: {}, headers: {} });
  expectTypeOf<
    Stream.Success<Effect.Success<typeof events>>
  >().toEqualTypeOf<Notebook.StreamEvent>();
  expectTypeOf<
    Stream.Success<Effect.Success<typeof extended>>
  >().toEqualTypeOf<ExperimentalNotebook.StreamEvent>();
  expectTypeOf<
    Stream.Success<Effect.Success<typeof catalog>>
  >().toEqualTypeOf<Host.StreamEvent>();
}

export function checkEventNarrowing(
  event: Notebook.StreamEvent,
  catalog: Host.StreamEvent,
  extended: ExperimentalNotebook.StreamEvent,
) {
  if (event.event === "cell") {
    expectTypeOf(event.data.cell.id).toEqualTypeOf<typeof S.CellId.Type>();
    // @ts-expect-error A cell message contains no runtime record.
    void event.data.runtime;
  }
  // @ts-expect-error Host records belong to the catalog stream.
  if (event.event === "host") {
    return;
  }
  // @ts-expect-error Cell records belong to the notebook stream.
  if (catalog.event === "cell") {
    return;
  }
  // @ts-expect-error Analysis requires explicitly selecting the experimental contract.
  if (event.event === "analysis") {
    return;
  }
  if (extended.event === "model.patched") {
    expectTypeOf(extended.data.patch).toEqualTypeOf<
      typeof ExperimentalSchemas.ModelPatch.Type
    >();
    expectTypeOf(extended.data.time).not.toBeUndefined();
  }
  if (extended.event === "model.posted") {
    expectTypeOf(extended.data.message).toEqualTypeOf<
      typeof ExperimentalSchemas.ModelPost.Type
    >();
    expectTypeOf(extended.data.time).not.toBeUndefined();
  }
  if (extended.event === "model.removed") {
    expectTypeOf(extended.data.id).toEqualTypeOf<
      typeof ExperimentalSchemas.ModelId.Type
    >();
  }
  if (extended.event === "analysis") {
    expectTypeOf(extended.data.analysis).toEqualTypeOf<
      typeof ExperimentalSchemas.Analysis.Type
    >();
    type Cell = (typeof extended.data.analysis.cells)[string];
    expectTypeOf<Cell>().toEqualTypeOf<
      typeof ExperimentalSchemas.CellAnalysis.Type
    >();
    expectTypeOf<Cell["diagnostics"][number]>().toEqualTypeOf<
      typeof ExperimentalSchemas.CellDiagnostic.Type
    >();
  }
}

// @ts-expect-error Event variants are private; consume the scoped unions.
void S.ReadyEvent;
// @ts-expect-error Event envelopes are private.
void S.HostMessage;

const runtime = {
  kind: "runtime",
  streams: ["notebook"],
  put: S.Runtime,
} as const;

export function checkRemovalEvents(enabled: boolean) {
  const { NotebookStreamEvent } = derive([
    { ...runtime, kind: "always", delete: true },
    { ...runtime, kind: "conditional", delete: enabled },
    { ...runtime, kind: "disabled", delete: false },
    runtime,
  ]);
  type Name = typeof NotebookStreamEvent.Type.event;
  expectTypeOf<Extract<Name, `${string}.removed`>>().toEqualTypeOf<
    "always.removed" | "conditional.removed"
  >();
}

// @ts-expect-error A leftover removable flag would silently drop runtime.removed.
defineFeature({ objects: [{ ...runtime, removable: true }] });
// @ts-expect-error Removal requires an id on the full record.
defineFeature({ objects: [{ ...runtime, put: S.Document, delete: true }] });
// @ts-expect-error A patch must identify the record it changes.
defineFeature({ objects: [{ ...runtime, patch: S.Document }] });
