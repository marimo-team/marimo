/* Copyright 2026 Marimo. All rights reserved. */

import { getAlertActions } from "@/core/alerts/state";
import { requestClientAtom } from "@/core/network/requests";
import type { JotaiStore } from "@/core/state/jotai";
import { aiEditModelAtom } from "./config";

const pendingChecks = new WeakMap<JotaiStore, object>();

export async function checkAiEditDependencies(store: JotaiStore) {
  const client = store.get(requestClientAtom);
  if (client === null) {
    return;
  }

  const model = store.get(aiEditModelAtom);
  const { setAiEditDependencyAlert } = getAlertActions(store);
  const check = {};
  pendingChecks.set(store, check);
  setAiEditDependencyAlert({ model, requirement: null });

  try {
    const { requirement } = await client.checkAiCompletionDependencies();
    if (
      pendingChecks.get(store) === check &&
      store.get(aiEditModelAtom) === model
    ) {
      setAiEditDependencyAlert({ model, requirement });
    }
  } finally {
    if (pendingChecks.get(store) === check) {
      pendingChecks.delete(store);
    }
  }
}
