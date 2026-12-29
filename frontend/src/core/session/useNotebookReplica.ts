/* Copyright 2026 Marimo. All rights reserved. */

/** The editor session's replica, following its backend while mounted. */

import type { ExecutionOutput as Execution } from "@marimo-team/client/protocol";
import {
  activeRunHistoryAtom,
  followRunHistory,
} from "@/components/tracing/run-history-store";
import { UI_ELEMENT_REGISTRY } from "../dom/uiregistry";
import { consoleObservers } from "../cells/execution-console";
import { useReducerActions } from "../cells/cells";
import { useStore } from "jotai";
import { useEffect, useMemo } from "react";
import useEvent from "react-use-event-hook";
import type {
  NotificationMessage,
  NotificationPayload,
} from "../kernel/messages";
import { activeModelDraftsAtom, createModelDrafts } from "@/core/notebook";
import { followAnyWidgets } from "@/plugins/impl/anywidget/host-transport";
import { WIDGET_REGISTRY } from "@/plugins/impl/anywidget/registry";
import {
  createNotebookReplica,
  createReplicaFrame,
  type NotebookReplica,
} from "../notebook/replica";
import {
  activeNotebookReplicaAtom,
  activeNotebookFrameAtom,
} from "./active-notebook";
import { createEditorBackend, type EditorBackendOptions } from "./backend";

type Options = EditorBackendOptions & {
  onExecution: (execution: Execution) => void;
  onNotification: (notification: NotificationPayload) => void;
};

export function useNotebookReplica(options: Options): NotebookReplica {
  const store = useStore();
  const { addLogs, startCellConsole } = useReducerActions();
  const { static: isStatic, snapshot, transportType } = options;
  const replica = useMemo(() => createNotebookReplica(store), [store]);
  const url = useEvent(options.url);
  const headers = useEvent(options.headers);
  const notebookUrl = useEvent(options.notebookUrl);
  const waitUntilReady = useEvent(options.waitUntilReady);
  const checkHealth = useEvent(options.checkHealth);
  const onExecution = useEvent(options.onExecution);
  const onNotification = useEvent(options.onNotification);
  // Opens nothing until the replica follows it.
  const backend = useMemo(
    () =>
      createEditorBackend({
        static: isStatic,
        snapshot,
        transportType,
        url,
        headers,
        notebookUrl,
        waitUntilReady,
        checkHealth,
      }),
    [
      isStatic,
      snapshot,
      transportType,
      url,
      headers,
      notebookUrl,
      waitUntilReady,
      checkHealth,
    ],
  );

  useEffect(() => {
    const lifetime = new AbortController();
    const { signal } = lifetime;
    const frame = createReplicaFrame(store, replica, { signal });
    store.set(activeRunHistoryAtom, followRunHistory(store, replica, signal));
    store.set(
      activeModelDraftsAtom,
      createModelDrafts({ store, replica, frame, signal }),
    );
    store.set(activeNotebookFrameAtom, frame);
    store.set(activeNotebookReplicaAtom, replica);
    const widgets = followAnyWidgets({
      store,
      replica,
      registry: WIDGET_REGISTRY,
      signal,
    });
    const disconnect = replica.connect(backend, {
      ...consoleObservers({ addLogs, startCellConsole }, onExecution),
      onModelEvent(event) {
        if (event.event === "model.posted") {
          const { id, content } = event.data.message;
          // The replica has applied the edit even if React has not rendered it.
          const model = store.get(replica.modelsAtom).get(id);
          if (model && Object.hasOwn(model.state, "value")) {
            UI_ELEMENT_REGISTRY.confirmCloneEdit(
              content,
              id,
              model.state.value,
            );
          }
        } else {
          // Confirmations are transient and cannot be replayed by a fresh snapshot.
          if (event.event === "model.removed") {
            UI_ELEMENT_REGISTRY.discardCloneEdits(event.data.id);
          } else if (
            event.event === "reset" ||
            event.event === "notebook.removed" ||
            event.event === "ready"
          ) {
            UI_ELEMENT_REGISTRY.discardCloneEdits();
          }
          widgets.onModelEvent(event);
        }
      },
      // The host validates the envelope, not the native notification contents.
      onNotification: (notification) => {
        const data = notification as NotificationMessage;
        if (data.op === "model-lifecycle" && widgets.active()) {
          return;
        }
        onNotification({ data });
      },
    });
    return () => {
      lifetime.abort();
      disconnect();
      if (store.get(activeNotebookFrameAtom) === frame) {
        store.set(activeNotebookFrameAtom, null);
        store.set(activeRunHistoryAtom, null);
        store.set(activeModelDraftsAtom, null);
      }
      if (store.get(activeNotebookReplicaAtom) === replica) {
        store.set(activeNotebookReplicaAtom, null);
      }
    };
  }, [
    replica,
    backend,
    store,
    onNotification,
    onExecution,
    addLogs,
    startCellConsole,
  ]);

  return replica;
}
