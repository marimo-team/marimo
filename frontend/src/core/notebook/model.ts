/* Copyright 2026 Marimo. All rights reserved. */

import type { WidgetModel, WidgetRpcs } from "@marimo-team/client";
import type { ModelId } from "@marimo-team/client/protocol";
import { atom, useAtomValue, useSetAtom } from "jotai";
import { useCallback, useMemo } from "react";
import { type z, ZodError } from "zod";
import { activeNotebookFrameAtom } from "../session/active-notebook";
import { createKeyedSelectorHook } from "../state/create-keyed-selector-hook";
import {
  activeModelDraftsAtom,
  type ModelChanges,
  type ModelContract,
  type ModelState,
} from "./model-drafts";

const displayedModels = atom((get) => {
  const frame = get(activeNotebookFrameAtom);
  return frame && get(frame.modelsAtom);
});
const useRecord = createKeyedSelectorHook(
  displayedModels,
  (models, id: ModelId) => models?.get(id),
);
const draftsAtom = atom((get) => {
  const session = get(activeModelDraftsAtom);
  return session && get(session.drafts);
});
const useDraft = createKeyedSelectorHook(
  draftsAtom,
  (map, id: ModelId) => map?.get(id)?.changes,
);
const readOnlyAtom = atom(false);
const ignorePatchAtom = atom(null, () => undefined);

export interface ReadyWidgetModel<
  Config,
  State extends ModelState,
  Rpcs extends WidgetRpcs = Record<never, never>,
> {
  status: "ready";
  config: Config;
  state: z.output<z.ZodObject<State>>;
  writable: boolean;
  rpcs: WidgetModel<Config, State, Rpcs>["rpcs"];
  patch: (changes: ModelChanges<Config, State>) => void;
}

type WidgetModelResult<
  Config,
  State extends ModelState,
  Rpcs extends WidgetRpcs,
> =
  | { status: "unavailable" }
  | { status: "error"; error: Error }
  | ReadyWidgetModel<Config, State, Rpcs>;

function fieldError(field: "config" | "state", error: ZodError) {
  return new ZodError(
    error.issues.map((issue) => ({ ...issue, path: [field, ...issue.path] })),
  );
}

export function useWidgetModel<
  Config,
  State extends ModelState,
  Rpcs extends WidgetRpcs = Record<never, never>,
>(
  contract: ModelContract<Config, State, Rpcs>,
  id: ModelId,
): WidgetModelResult<Config, State, Rpcs> {
  const session = useAtomValue(activeModelDraftsAtom);
  const writable = useAtomValue(session?.writableAtom ?? readOnlyAtom);
  const submit = useSetAtom(session?.patchAtom ?? ignorePatchAtom);
  const patch = useCallback(
    (changes: ModelChanges<Config, State>) => submit({ id, contract, changes }),
    [submit, id, contract],
  );
  const rpcs = useMemo(
    () => session?.rpcs(id, contract),
    [session, id, contract],
  );
  const record = useRecord(id);
  const draft = useDraft(id);
  const rawConfig = record?.config;
  const rawState = record?.state;
  const config = useMemo(
    () => rawConfig && contract.config.safeParse(rawConfig),
    [contract, rawConfig],
  );
  const state = useMemo(
    () =>
      rawState &&
      contract.state.safeParse(draft ? { ...rawState, ...draft } : rawState),
    [contract, rawState, draft],
  );
  if (!record || !config || !state || !rpcs) {
    return { status: "unavailable" };
  }
  if (record.contract !== contract.id) {
    return {
      status: "error",
      error: new Error(`Expected ${contract.id}, received ${record.contract}`),
    };
  }
  if (!config.success) {
    return { status: "error", error: fieldError("config", config.error) };
  }
  if (!state.success) {
    return { status: "error", error: fieldError("state", state.error) };
  }
  return {
    status: "ready",
    config: config.data,
    state: state.data,
    writable,
    rpcs,
    patch,
  };
}
