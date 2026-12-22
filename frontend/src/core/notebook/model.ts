/* Copyright 2026 Marimo. All rights reserved. */

import type { ModelId } from "@marimo-team/client/protocol";
import { atom, useAtomValue, useSetAtom } from "jotai";
import { useCallback, useMemo } from "react";
import { activeNotebookFrameAtom } from "../session/active-notebook";
import { createKeyedSelectorHook } from "../state/create-keyed-selector-hook";
import {
  activeModelDraftsAtom,
  type ModelChanges,
  type ModelContract,
  type ModelShape,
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

export function useWidgetModel<Config, Shape extends ModelShape>(
  contract: ModelContract<Config, Shape>,
  id: ModelId,
) {
  const session = useAtomValue(activeModelDraftsAtom);
  const writable = useAtomValue(session?.writableAtom ?? readOnlyAtom);
  const submit = useSetAtom(session?.patchAtom ?? ignorePatchAtom);
  const patch = useCallback(
    (changes: ModelChanges<Config, Shape>) => submit({ id, contract, changes }),
    [submit, id, contract],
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
  if (record?.contract !== contract.id || !config?.success || !state?.success) {
    return null;
  }
  return { config: config.data, state: state.data, writable, patch };
}
