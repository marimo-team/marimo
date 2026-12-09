/* Copyright 2026 Marimo. All rights reserved. */

/** Backend-confirmed notebook state, independent of React and transports. */

export type { NotebookBackend } from "./backend";
export {
  createReplicaFrame,
  type FrameSource,
  type ReplicaFrame,
} from "./frame";
export {
  type CloseDecision,
  ConnectionClosedReason,
  ConnectionState,
  type ConnectionStatus,
} from "./connection";
export {
  EDITOR_EVENT_KINDS,
  createNotebookReplica,
  type NotebookReplica,
} from "./replica";
export { ModelRpcError } from "./model-rpc";
export type { Document } from "./resources/document";
export {
  type Execution,
  type Executions,
  type Item,
  itemsInOrder,
} from "./resources/executions";
export type { Result, Results } from "./resources/results";
export {
  completedAt,
  sourceForCell,
  dependsOn,
  type Shown,
  shown,
  startedAt,
} from "./execution-state";
export type { RetainedRun, RunHistory } from "./run-history";
