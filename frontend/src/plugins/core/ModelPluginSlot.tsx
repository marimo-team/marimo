/* Copyright 2026 Marimo. All rights reserved. */
import { atom, useAtomValue, useStore } from "jotai";
import { type JSX, useEffect, useId, useState } from "react";
import useEvent from "react-use-event-hook";
import {
  activeNotebookFrameAtom,
  activeNotebookReplicaAtom,
} from "@/core/session/active-notebook";
import { createKeyedAtomHook } from "@/core/state/create-keyed-atom-hook";
import { Functions } from "@/utils/functions";
import type { IPlugin, IPluginProps, Setter } from "../types";

const useRecord = createKeyedAtomHook((id: string) =>
  atom((get) => {
    const frame = get(activeNotebookFrameAtom);
    return frame && get(frame.modelsAtom).get(id);
  }),
);
const useDraft = createKeyedAtomHook((id: string) =>
  atom((get) => {
    const frame = get(activeNotebookFrameAtom);
    return frame && get(frame.modelDraftsAtom).get(id);
  }),
);
const writableAtom = atom((get) => {
  const frame = get(activeNotebookFrameAtom);
  return frame && get(frame.notebookAtom)?.operations.includes("model.update");
});

export function ModelPluginSlot<S>({
  id,
  model,
  initialValue,
  children,
}: {
  id: string;
  model: NonNullable<IPlugin<S>["model"]>;
  initialValue: S;
  children: (
    binding: Pick<
      IPluginProps<S, unknown>,
      "value" | "readOnly" | "setValue" | "setPreview"
    >,
  ) => JSX.Element;
}) {
  const record = useRecord(id);
  const draft = useDraft(id);
  const writable = useAtomValue(writableAtom);
  const store = useStore();
  const owner = useId();
  const replica = useAtomValue(activeNotebookReplicaAtom);
  useEffect(
    () => () => replica?.previewModelValue(id, owner),
    [replica, id, owner],
  );
  const [lastConfirmed, setLastConfirmed] = useState(() => initialValue);
  const confirmed = record?.state.value;
  const valid = record?.contract === model.contract && model.isValue(confirmed);
  if (valid && !Object.is(confirmed, lastConfirmed)) {
    setLastConfirmed(() => confirmed);
  }
  const setValue: Setter<S> = useEvent((update) => {
    if (!replica) {
      return;
    }
    const current = store.get(replica.modelsAtom).get(id);
    const pending = store.get(replica.modelDraftsAtom).get(id);
    const previous = pending ? pending.value : current?.state.value;
    if (current?.contract !== model.contract || !model.isValue(previous)) {
      return;
    }
    const next = Functions.asUpdater(update)(previous);
    if (model.isValue(next)) {
      replica.writeModelValue(id, next);
    }
  });
  const value = valid ? confirmed : lastConfirmed;
  return children({
    value: valid && draft && model.isValue(draft.value) ? draft.value : value,
    setPreview: (value) => {
      if (value === undefined) {
        replica?.previewModelValue(id, owner);
      } else if (valid && writable && model.isValue(value)) {
        replica?.previewModelValue(id, owner, value);
      }
    },
    readOnly: !writable || !valid,
    setValue,
  });
}
