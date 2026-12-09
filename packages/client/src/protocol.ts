/* Copyright 2026 Marimo. All rights reserved. */
// Generated from packages/host-protocol. Do not edit.
// Regenerate with: pnpm --dir packages/client codegen

import * as zod from "zod";

export const Timestamp = zod.iso
  .datetime({ offset: true })
  .describe("A date and time with its offset from UTC, as RFC 3339 writes it.");

export type Timestamp = zod.input<typeof Timestamp>;
export type TimestampOutput = zod.output<typeof Timestamp>;

export const Host = zod
  .object({
    operations: zod
      .array(zod.string())
      .describe(
        "The operations this host implements, such as `runtime.start`. Whether a client may call one on a given project or notebook is that object's `operations`. Clients accept names they do not recognize.",
      ),
  })
  .describe(
    "What the host can do. There is exactly one host object, and it is\nthe first object in a snapshot when the filter includes `host`.\nA resumed stream only sends it if its operations changed since\nthe cursor. The host sends it again if its operations change.\n",
  );

export type Host = zod.input<typeof Host>;
export type HostOutput = zod.output<typeof Host>;

export const HostMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    host: Host,
  })
  .describe("The data of the `host` event. The host as it now is.");

export type HostMessage = zod.input<typeof HostMessage>;
export type HostMessageOutput = zod.output<typeof HostMessage>;

export const HostEvent = zod
  .object({
    event: zod.enum(["host"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: HostMessage,
  })
  .describe("The `host` event, carried by the catalog stream.");

export type HostEvent = zod.input<typeof HostEvent>;
export type HostEventOutput = zod.output<typeof HostEvent>;

export const ProjectId = zod
  .string()
  .min(1)
  .describe(
    "Identifies a project. Unique within the host and unchanged while the project exists.",
  );

export type ProjectId = zod.input<typeof ProjectId>;
export type ProjectIdOutput = zod.output<typeof ProjectId>;

export const ProjectStatus = zod
  .enum(["indexing", "indexed", "partial"])
  .describe(
    "How far a host has gotten finding the notebooks in a project.\nWhile it is `indexing`, more notebooks are coming. Once it is\n`indexed`, the host believes it has found every notebook under the\nroot. A `partial` project is one the host stopped scanning on\npurpose, or one with something it could not read.\n",
  );

export type ProjectStatus = zod.input<typeof ProjectStatus>;
export type ProjectStatusOutput = zod.output<typeof ProjectStatus>;

export const Project = zod
  .object({
    id: ProjectId,
    name: zod
      .string()
      .describe(
        "A label to show people, usually the name of the root directory.",
      ),
    root: zod
      .union([zod.string(), zod.null()])
      .describe(
        "The absolute path of the project's directory, written the way the host's operating system writes paths. Null when the project has no directory.",
      ),
    status: ProjectStatus,
    message: zod
      .union([zod.string(), zod.null()])
      .describe(
        "Why the host stopped scanning. Null unless `status` is `partial`.",
      ),
    operations: zod
      .array(zod.string())
      .describe(
        "Operations this client may call on the project, today `notebook.create`. A subset of `host.operations` selected by the client's permissions, independently of the project's current state. The host sends the project again when it changes.",
      ),
  })
  .describe(
    "A project is a group of notebooks that the host presents together, usually a directory.",
  );

export type Project = zod.input<typeof Project>;
export type ProjectOutput = zod.output<typeof Project>;

export const ProjectMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    project: Project,
  })
  .describe("The data of the `project` event. The project as it now is.");

export type ProjectMessage = zod.input<typeof ProjectMessage>;
export type ProjectMessageOutput = zod.output<typeof ProjectMessage>;

export const ProjectEvent = zod
  .object({
    event: zod.enum(["project"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: ProjectMessage,
  })
  .describe("The `project` event, carried by the catalog stream.");

export type ProjectEvent = zod.input<typeof ProjectEvent>;
export type ProjectEventOutput = zod.output<typeof ProjectEvent>;

export const NotebookId = zod
  .string()
  .min(1)
  .describe(
    "Identifies a notebook. Unique within the host and unchanged while the notebook exists.",
  );

export type NotebookId = zod.input<typeof NotebookId>;
export type NotebookIdOutput = zod.output<typeof NotebookId>;

export const Notebook = zod
  .object({
    id: NotebookId,
    project_id: ProjectId,
    path: zod
      .union([zod.string(), zod.null()])
      .describe(
        "The file's path relative to the project root, written the way the host's operating system writes paths. Null when the notebook has no file, such as one not yet saved, or one deleted while a runtime still refers to it.",
      ),
    name: zod
      .string()
      .describe(
        "A label to show people. Derived from the filename when the host has nothing better.",
      ),
    operations: zod
      .array(zod.string())
      .describe(
        "Operations this client may call on the notebook, such as `notebook.edit` or `runtime.start`. A subset of `host.operations` selected by the client's permissions, independently of the notebook's current state. The `runtime` object shows whether a runtime is attached, and preconditions still apply when an operation is called. The host sends the notebook again when it changes.",
      ),
    modified_at: zod
      .union([Timestamp, zod.null()])
      .describe(
        "A hint of when the file was last modified, for display and ordering. It can lag, since a host need not send the notebook again when only this value changes. Null when the host does not know.",
      ),
  })
  .describe(
    "A notebook is a document and its results as the host knows them,\nusually backed by a file. Its kernel, when it has one, is a\nseparate object, the runtime.\n",
  );

export type Notebook = zod.input<typeof Notebook>;
export type NotebookOutput = zod.output<typeof Notebook>;

export const NotebookMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    notebook: Notebook,
  })
  .describe("The data of the `notebook` event. The notebook as it now is.");

export type NotebookMessage = zod.input<typeof NotebookMessage>;
export type NotebookMessageOutput = zod.output<typeof NotebookMessage>;

export const NotebookEvent = zod
  .object({
    event: zod.enum(["notebook"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: NotebookMessage,
  })
  .describe(
    "The `notebook` event, carried by the catalog and notebook streams.",
  );

export type NotebookEvent = zod.input<typeof NotebookEvent>;
export type NotebookEventOutput = zod.output<typeof NotebookEvent>;

const CellId = zod
  .string()
  .min(1)
  .describe(
    "Identifies a cell within its notebook. Stable while the host serves the notebook; whether it survives a reload of the store depends on the format. `setup` is the setup cell.",
  )
  .brand("CellId");
type CellId = zod.output<typeof CellId>;
export type { CellId };
export type CellIdOutput = zod.output<typeof CellId>;

export const Etag = zod
  .string()
  .min(1)
  .describe(
    "An identifier a host derives from content, so the same content has the same etag. It is opaque to clients. They read etags from the stream and from responses, and send them back as preconditions.",
  );

export type Etag = zod.input<typeof Etag>;
export type EtagOutput = zod.output<typeof Etag>;

export const Document = zod
  .object({
    notebook_id: NotebookId.describe("The notebook this document belongs to."),
    order: zod
      .array(CellId)
      .describe(
        "Cell ids in display order. A permutation of the notebook's cells, each appearing exactly once.",
      ),
    app_config: zod
      .looseObject({})
      .describe(
        "Notebook-level settings, the keyword arguments to `marimo.App` such as `width` and `app_title`. Informational for now; no change sets it over this protocol.",
      ),
    etag: Etag.describe(
      "Identifies the document as currently applied. It changes when the order, the app config, or any cell's `etag` does.",
    ),
    saved_etag: zod
      .union([Etag, zod.null()])
      .describe(
        "Identifies the document as last written to the host's store, computed the same way over that state. Equal to `etag` when every accepted change has been persisted. Null when nothing has been persisted, which is the case for a scratch copy.",
      ),
    order_etag: Etag.describe(
      "Identifies the order alone. Editing a cell does not change it.",
    ),
    app_config_etag: Etag.describe("Identifies the app config alone."),
    version: zod
      .int()
      .min(1)
      .describe(
        "Counts changes to the cells, the order, or the app config. A save does not advance it. Comparable only within one notebook while it is in the catalog.",
      ),
  })
  .describe(
    "The document as a whole, without its cells, which are their own\nobjects: the cell order and app config. One per notebook,\nand removed with it. The order and the app\nconfig carry their own etags, so an edit to one does not conflict\nwith an edit to the other, or with edits to cells.\n",
  );

export type Document = zod.input<typeof Document>;
export type DocumentOutput = zod.output<typeof Document>;

export const DocumentMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    document: Document,
  })
  .describe("The data of the `document` event. The document as it now is.");

export type DocumentMessage = zod.input<typeof DocumentMessage>;
export type DocumentMessageOutput = zod.output<typeof DocumentMessage>;

export const DocumentEvent = zod
  .object({
    event: zod.enum(["document"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: DocumentMessage,
  })
  .describe("The `document` event, carried by the notebook stream.");

export type DocumentEvent = zod.input<typeof DocumentEvent>;
export type DocumentEventOutput = zod.output<typeof DocumentEvent>;

export const CellConfig = zod
  .object({
    column: zod
      .union([zod.int(), zod.null()])
      .describe(
        "The column the cell sits in, for multi-column layouts. Null in a single column.",
      ),
    disabled: zod.boolean().describe("Whether the cell is kept from running."),
    hide_code: zod
      .boolean()
      .describe(
        "Whether clients hide the code by default. This is a presentation preference; source availability is represented by `Cell.code`.",
      ),
    expand_output: zod
      .boolean()
      .describe(
        "Whether clients show the full output rather than a scrolled box.",
      ),
  })
  .describe(
    "How a cell is laid out and whether it runs. Every field is always present, so a cell's etag is well defined.",
  );

export type CellConfig = zod.input<typeof CellConfig>;
export type CellConfigOutput = zod.output<typeof CellConfig>;

export const CodeFingerprint = zod
  .string()
  .min(1)
  .describe(
    "Opaque code identity assigned by the host. Clients compare cell and execution fingerprints for freshness. Incompatible schemes MUST produce distinct fingerprints.",
  );

export type CodeFingerprint = zod.input<typeof CodeFingerprint>;
export type CodeFingerprintOutput = zod.output<typeof CodeFingerprint>;

export const Cell = zod
  .object({
    id: CellId,
    notebook_id: NotebookId,
    code: zod
      .union([zod.string(), zod.null()])
      .describe(
        "The cell's source code, with newline line endings, or null when the host does not expose source to this client. An empty string is an empty cell. A host normalizes other line endings when it loads a file. Source availability does not grant editing permission; see the notebook's operations.",
      ),
    name: zod
      .string()
      .describe(
        "The cell's name. `_` for an anonymous cell; otherwise a Python identifier, unique within the notebook.",
      ),
    config: CellConfig,
    etag: Etag.describe(
      "Precondition for edits and cell runs. Covers exact source, name, and config.",
    ),
    code_fingerprint: CodeFingerprint.describe(
      "Fingerprint of the actual source, including when `code` is null. Formatting-only edits may preserve it. Independent of cell name, config, and source visibility.",
    ),
    version: zod
      .int()
      .min(1)
      .describe(
        "The document version at which the cell was created or last changed.",
      ),
  })
  .describe(
    "A unit of code and configuration in the document. A cell event\nfires when its code, name, or config changes. Markdown and SQL\ncells are code that calls `mo.md` or `mo.sql`; a client chooses\nthe editor to show.\n",
  );

export type Cell = zod.input<typeof Cell>;
export type CellOutput = zod.output<typeof Cell>;

export const CellMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    cell: Cell,
  })
  .describe("The data of the `cell` event. The cell as it now is.");

export type CellMessage = zod.input<typeof CellMessage>;
export type CellMessageOutput = zod.output<typeof CellMessage>;

export const CellEvent = zod
  .object({
    event: zod.enum(["cell"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: CellMessage,
  })
  .describe("The `cell` event, carried by the notebook stream.");

export type CellEvent = zod.input<typeof CellEvent>;
export type CellEventOutput = zod.output<typeof CellEvent>;

export const RuntimeId = zod
  .string()
  .min(1)
  .describe(
    "Identifies a runtime. Unique within the host; every start and restart creates a new id.",
  );

export type RuntimeId = zod.input<typeof RuntimeId>;
export type RuntimeIdOutput = zod.output<typeof RuntimeId>;

export const RuntimeStarting = zod.object({
  status: zod.enum(["starting"]),
  message: zod
    .union([zod.string(), zod.null()])
    .describe(
      "A note about progress, such as the packages being installed. Null when the host has nothing to report.",
    ),
});

export type RuntimeStarting = zod.input<typeof RuntimeStarting>;
export type RuntimeStartingOutput = zod.output<typeof RuntimeStarting>;

export const RuntimeReady = zod.object({
  status: zod.enum(["ready"]),
});

export type RuntimeReady = zod.input<typeof RuntimeReady>;
export type RuntimeReadyOutput = zod.output<typeof RuntimeReady>;

export const RuntimeStopping = zod.object({
  status: zod.enum(["stopping"]),
});

export type RuntimeStopping = zod.input<typeof RuntimeStopping>;
export type RuntimeStoppingOutput = zod.output<typeof RuntimeStopping>;

export const RuntimeStoppedOutcome = zod.object({
  kind: zod.enum(["stopped"]),
});

export type RuntimeStoppedOutcome = zod.input<typeof RuntimeStoppedOutcome>;
export type RuntimeStoppedOutcomeOutput = zod.output<
  typeof RuntimeStoppedOutcome
>;

export const RuntimeFailedOutcome = zod.object({
  kind: zod.enum(["failed"]),
  message: zod
    .union([zod.string(), zod.null()])
    .describe(
      "Why the kernel could not start or why it exited, to show people. Null when the host does not know.",
    ),
});

export type RuntimeFailedOutcome = zod.input<typeof RuntimeFailedOutcome>;
export type RuntimeFailedOutcomeOutput = zod.output<
  typeof RuntimeFailedOutcome
>;

export const RuntimeOutcome = zod
  .union([RuntimeStoppedOutcome, RuntimeFailedOutcome])
  .describe(
    "How a runtime ended, tagged on `kind`. A `stopped` runtime was\nended by a client or the host. A `failed` runtime could not start,\nor its kernel exited unexpectedly.\n",
  );

export type RuntimeOutcome = zod.input<typeof RuntimeOutcome>;
export type RuntimeOutcomeOutput = zod.output<typeof RuntimeOutcome>;

export const RuntimeEnded = zod.object({
  status: zod.enum(["ended"]),
  ended_at: Timestamp.describe("When the runtime ended."),
  outcome: RuntimeOutcome,
});

export type RuntimeEnded = zod.input<typeof RuntimeEnded>;
export type RuntimeEndedOutput = zod.output<typeof RuntimeEnded>;

export const RuntimeState = zod
  .union([RuntimeStarting, RuntimeReady, RuntimeStopping, RuntimeEnded])
  .describe(
    "Where a runtime is in its life, tagged on `status`. A `starting`\nruntime is bringing its kernel up. A `ready` runtime accepts work.\nA `stopping` runtime is shutting its kernel down. An `ended`\nruntime has no kernel and does not change again.\n",
  );

export type RuntimeState = zod.input<typeof RuntimeState>;
export type RuntimeStateOutput = zod.output<typeof RuntimeState>;

export const Runtime = zod
  .object({
    id: RuntimeId,
    notebook_id: NotebookId,
    marimo_version: zod
      .union([zod.string(), zod.null()])
      .describe(
        "The version of marimo running the kernel. Null until the host knows it.",
      ),
    created_at: Timestamp.describe(
      "When the host created this runtime and began starting it.",
    ),
    state: RuntimeState,
  })
  .describe(
    "A runtime is a kernel attached to one notebook, and a notebook has\nat most one. It ends when a client or the host stops it or its\nprocess exits. The notebook keeps the ended runtime, so clients can\nsee how it ended, until another one starts or the notebook closes.\nThe host then sends `runtime.removed`. Every start and restart\ncreates a new runtime with a new id. Executions carry their producer's\nruntime id, and their results are live while that runtime has not ended.\n",
  );

export type Runtime = zod.input<typeof Runtime>;
export type RuntimeOutput = zod.output<typeof Runtime>;

export const RuntimeMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    runtime: Runtime,
  })
  .describe("The data of the `runtime` event. The runtime as it now is.");

export type RuntimeMessage = zod.input<typeof RuntimeMessage>;
export type RuntimeMessageOutput = zod.output<typeof RuntimeMessage>;

export const RuntimeEvent = zod
  .object({
    event: zod.enum(["runtime"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: RuntimeMessage,
  })
  .describe(
    "The `runtime` event, carried by the catalog and notebook streams.",
  );

export type RuntimeEvent = zod.input<typeof RuntimeEvent>;
export type RuntimeEventOutput = zod.output<typeof RuntimeEvent>;

export const AttachmentId = zod
  .string()
  .min(1)
  .describe("Identifies an attachment. Unique within the host.");

export type AttachmentId = zod.input<typeof AttachmentId>;
export type AttachmentIdOutput = zod.output<typeof AttachmentId>;

export const attachmentIdentityOneMax = 128;

export const attachmentIdentityOneRegExp = new RegExp("^[!-~]+$");
export const attachmentKindRegExp = new RegExp("^[a-z0-9-]+$");
export const attachmentNameOneMax = 256;

export const Attachment = zod
  .object({
    id: AttachmentId,
    notebook_id: NotebookId,
    identity: zod
      .union([
        zod
          .string()
          .min(1)
          .max(attachmentIdentityOneMax)
          .regex(attachmentIdentityOneRegExp),
        zod.null(),
      ])
      .describe(
        "The opaque client identity supplied by `Marimo-Attachment-Identity`.\nNull when none was supplied. Consumers can group attachments\nwith the same identity within a host. It does not identify an\nindividual connection or change its lifetime.\n",
      ),
    kind: zod
      .string()
      .regex(attachmentKindRegExp)
      .describe(
        "What kind of thing is attached, supplied by `Marimo-Attachment-Kind`, such as `browser`, `editor`, or `agent`. Defaults to `client` when the header is omitted. Clients accept kinds they do not recognize.",
      ),
    name: zod
      .union([zod.string().max(attachmentNameOneMax), zod.null()])
      .describe(
        "A label to show people, supplied by `Marimo-Attachment-Name`, such as the browser or editor's name. Null when the header is omitted or empty.",
      ),
    created_at: Timestamp.describe("When it attached."),
  })
  .describe(
    "An attachment is a consumer connected to a notebook, such as a\nbrowser tab, an editor, or an agent. Opening the notebook's stream\ncreates one. It is removed when that connection closes, and not\nwhen the notebook's runtime stops or restarts. Each stream has its\nown attachment, even when several share a client identity.\n",
  );

export type Attachment = zod.input<typeof Attachment>;
export type AttachmentOutput = zod.output<typeof Attachment>;

export const AttachmentMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    attachment: Attachment,
  })
  .describe("The data of the `attachment` event. The attachment as it now is.");

export type AttachmentMessage = zod.input<typeof AttachmentMessage>;
export type AttachmentMessageOutput = zod.output<typeof AttachmentMessage>;

export const AttachmentEvent = zod
  .object({
    event: zod.enum(["attachment"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: AttachmentMessage,
  })
  .describe(
    "The `attachment` event, carried by the catalog and notebook streams.",
  );

export type AttachmentEvent = zod.input<typeof AttachmentEvent>;
export type AttachmentEventOutput = zod.output<typeof AttachmentEvent>;

const RunId = zod
  .string()
  .min(1)
  .describe(
    "Identifies a run independently of the request's `Idempotency-Key`. Events carry the key in `request_id`.",
  )
  .brand("RunId");
type RunId = zod.output<typeof RunId>;
export type { RunId };
export type RunIdOutput = zod.output<typeof RunId>;

export const RunCellsOrigin = zod.object({
  kind: zod.enum(["cells"]),
  cell_ids: zod
    .array(CellId)
    .min(1)
    .describe(
      "The cells the run was requested for. Fixed when the run is accepted, so a client can tell which cells a queued run will reach before the runtime has planned their executions. Each one's execution in this run reports the fingerprint of the source accepted for it.",
    ),
});

export type RunCellsOrigin = zod.input<typeof RunCellsOrigin>;
export type RunCellsOriginOutput = zod.output<typeof RunCellsOrigin>;

export const RunCodeOrigin = zod.object({
  kind: zod.enum(["code"]),
  code: zod
    .string()
    .describe(
      "The submitted code, which the run's scratch execution evaluates.",
    ),
});

export type RunCodeOrigin = zod.input<typeof RunCodeOrigin>;
export type RunCodeOriginOutput = zod.output<typeof RunCodeOrigin>;

export const RunRuntimeOrigin = zod.object({
  kind: zod.enum(["runtime"]),
});

export type RunRuntimeOrigin = zod.input<typeof RunRuntimeOrigin>;
export type RunRuntimeOriginOutput = zod.output<typeof RunRuntimeOrigin>;

export const RunOrigin = zod
  .union([RunCellsOrigin, RunCodeOrigin, RunRuntimeOrigin])
  .describe(
    "What a run was given when it was created, tagged on `kind`. A\n`cells` run was given the cells in `cell_ids`. A `code` run was\ngiven the code in `code`, which its scratch execution evaluates. A\n`runtime` run was given neither. The runtime scheduled it in\nresponse to a change, such as the cells that read a UI element\nafter its value changes. Other kinds are defined by later versions\nof this protocol.\n",
  );

export type RunOrigin = zod.input<typeof RunOrigin>;
export type RunOriginOutput = zod.output<typeof RunOrigin>;

export const RunQueued = zod.object({
  status: zod.enum(["queued"]),
});

export type RunQueued = zod.input<typeof RunQueued>;
export type RunQueuedOutput = zod.output<typeof RunQueued>;

export const RunRunning = zod.object({
  status: zod.enum(["running"]),
  started_at: Timestamp.describe("When the first execution started."),
});

export type RunRunning = zod.input<typeof RunRunning>;
export type RunRunningOutput = zod.output<typeof RunRunning>;

export const SucceededOutcome = zod.object({
  kind: zod.enum(["succeeded"]),
});

export type SucceededOutcome = zod.input<typeof SucceededOutcome>;
export type SucceededOutcomeOutput = zod.output<typeof SucceededOutcome>;

export const RunFailedOutcome = zod.object({
  kind: zod.enum(["failed"]),
  message: zod
    .union([zod.string(), zod.null()])
    .describe(
      "Why the host could not finish the cycle, to show people. Null when the run failed because an execution's code raised.",
    ),
});

export type RunFailedOutcome = zod.input<typeof RunFailedOutcome>;
export type RunFailedOutcomeOutput = zod.output<typeof RunFailedOutcome>;

export const CancelledOutcome = zod.object({
  kind: zod.enum(["cancelled"]),
});

export type CancelledOutcome = zod.input<typeof CancelledOutcome>;
export type CancelledOutcomeOutput = zod.output<typeof CancelledOutcome>;

export const RunOutcome = zod
  .union([SucceededOutcome, RunFailedOutcome, CancelledOutcome])
  .describe(
    "How a run ended, tagged on `kind`. `succeeded` means its work\nsettled without an execution failing or being cancelled. `failed`\nmeans an execution's code raised or the host could not finish the\ncycle. An execution skipped because of another cell does not fail\nits run. `cancelled` means the cycle was cut short by a cancel,\nan interrupt, or its runtime stopping, even if an earlier execution\nfailed. Execution outcomes retain their individual results.\n",
  );

export type RunOutcome = zod.input<typeof RunOutcome>;
export type RunOutcomeOutput = zod.output<typeof RunOutcome>;

export const RunCompleted = zod.object({
  status: zod.enum(["completed"]),
  started_at: zod
    .union([Timestamp, zod.null()])
    .describe("When the first execution started. Null if none started."),
  completed_at: Timestamp.describe("When the run ended."),
  outcome: RunOutcome.describe(
    "An execution failure does not complete a run while other work remains. Interruption must have taken effect, not merely been requested.",
  ),
});

export type RunCompleted = zod.input<typeof RunCompleted>;
export type RunCompletedOutput = zod.output<typeof RunCompleted>;

export const RunState = zod
  .union([RunQueued, RunRunning, RunCompleted])
  .describe(
    "Where a run is in its lifecycle, tagged on `status`. A run is\n`queued` until its first execution starts and `running` until the\ncycle has settled or been terminated. It is `completed` once all\nmember executions are terminal and no more can be scheduled in this\nrun, and that state is final. A run can complete with no executions.\n",
  );

export type RunState = zod.input<typeof RunState>;
export type RunStateOutput = zod.output<typeof RunState>;

export const Run = zod
  .object({
    id: RunId,
    notebook_id: NotebookId,
    runtime_id: RuntimeId.describe("The runtime that produced this run."),
    origin: RunOrigin,
    created_at: Timestamp.describe(
      "When the host accepted the run, or when the runtime scheduled it.",
    ),
    state: RunState,
  })
  .describe(
    "One bounded cycle of notebook work initiated by an action. It\nincludes synchronous callbacks and reactive work owned and awaited\nby the runtime's scheduler. Context inherited by an independent task\nrecords provenance, not ownership of the cycle. The host completes it\nonly after all member executions have ended and scheduling for the\ncycle has finished. Completion fixes its status and execution membership.\nIndependently triggered later work starts another run, even when\nits cause belongs to an earlier run. Every consumer attached to\nthe notebook sees it.\n\nRetention is up to the host and independent of replay history.\nHosts SHOULD retain ephemeral results briefly after completion to\nallow reconnection. A cell result may outlive its run.\n",
  );

export type Run = zod.input<typeof Run>;
export type RunOutput = zod.output<typeof Run>;

export const RunMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    run: Run,
  })
  .describe("The data of the `run` event. The run as it now is.");

export type RunMessage = zod.input<typeof RunMessage>;
export type RunMessageOutput = zod.output<typeof RunMessage>;

export const RunEvent = zod
  .object({
    event: zod.enum(["run"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: RunMessage,
  })
  .describe("The `run` event, carried by the notebook stream.");

export type RunEvent = zod.input<typeof RunEvent>;
export type RunEventOutput = zod.output<typeof RunEvent>;

export const ExecutionId = zod
  .string()
  .min(1)
  .describe("Identifies an execution. Unique within the host.");

export type ExecutionId = zod.input<typeof ExecutionId>;
export type ExecutionIdOutput = zod.output<typeof ExecutionId>;

export const ExecutionQueued = zod.object({
  status: zod.enum(["queued"]),
});

export type ExecutionQueued = zod.input<typeof ExecutionQueued>;
export type ExecutionQueuedOutput = zod.output<typeof ExecutionQueued>;

export const ExecutionRunning = zod.object({
  status: zod.enum(["running"]),
  started_at: Timestamp.describe("When the code started executing."),
});

export type ExecutionRunning = zod.input<typeof ExecutionRunning>;
export type ExecutionRunningOutput = zod.output<typeof ExecutionRunning>;

export const positionLineMin = 0;

export const positionCharacterMin = 0;

export const Position = zod
  .object({
    line: zod
      .int()
      .min(positionLineMin)
      .describe("Zero-based line within the code."),
    character: zod
      .int()
      .min(positionCharacterMin)
      .describe("Zero-based offset in the line, in UTF-16 code units."),
  })
  .describe("A position within code, using LSP coordinates.");

export type Position = zod.input<typeof Position>;
export type PositionOutput = zod.output<typeof Position>;

export const Range = zod
  .object({
    start: Position,
    end: Position.describe(
      "Exclusive end. Equal to start when only a point is known.",
    ),
  })
  .describe("A span within code.");

export type Range = zod.input<typeof Range>;
export type RangeOutput = zod.output<typeof Range>;

export const Media = zod
  .object({
    mimetype: zod
      .string()
      .describe("The format of `data`, such as `text/html` or `image/png`."),
    data: zod
      .string()
      .describe(
        "The rendered value, embedded so clients can display it independently of the runtime. JSON mimetypes are encoded as text and binary mimetypes as base64.",
      ),
  })
  .describe("A rendered value.");

export type Media = zod.input<typeof Media>;
export type MediaOutput = zod.output<typeof Media>;

export const Related = zod
  .object({
    cell_id: CellId,
    range: zod
      .union([Range, zod.null()])
      .describe("Where in that cell, when known."),
    message: zod
      .string()
      .describe("What that cell contributes, such as `reads x from C`."),
  })
  .describe("A cell involved in an error, possibly the one carrying it.");

export type Related = zod.input<typeof Related>;
export type RelatedOutput = zod.output<typeof Related>;

export const Error = zod
  .object({
    kind: zod
      .string()
      .describe(
        "The producer's identifier, scoped by source. Open; this protocol defines `exception` and `internal` for executions. Clients show unrecognized kinds as plain errors.",
      ),
    message: zod
      .string()
      .describe("A description of the error to show people."),
    source: zod
      .union([zod.string(), zod.null()])
      .describe(
        "Who produced it, such as `marimo` or a SQL analyzer. Scopes kind.",
      ),
    severity: zod
      .enum(["error", "warning", "information", "hint"])
      .describe(
        "Error unless the producer says otherwise. Only error affects scheduling.",
      ),
    range: zod
      .union([Range, zod.null()])
      .describe("Where in the code, when known."),
    name: zod
      .union([zod.string(), zod.null()])
      .describe(
        "The exception class, such as `ZeroDivisionError`. Set when kind is exception, null otherwise.",
      ),
    traceback: zod
      .union([Media, zod.null()])
      .describe(
        "The traceback as rendered by the runtime, plain text or HTML by its mimetype. Null when unavailable or not shown.",
      ),
    related: zod
      .array(Related)
      .describe(
        "Every involved cell, including this one, in canonical order. Each copy of a cross-cell error carries the same list; clients deduplicate on kind and related cell ids. Empty when the error involves this code alone.",
      ),
  })
  .describe(
    "A problem shaped like an LSP diagnostic. Further members are\nkind-specific, as in Problem Details, and a client ignores\nmembers it does not know.\n",
  );

export type Error = zod.input<typeof Error>;
export type ErrorOutput = zod.output<typeof Error>;

export const ExecutionFailedOutcome = zod.object({
  kind: zod.enum(["failed"]),
  error: Error,
});

export type ExecutionFailedOutcome = zod.input<typeof ExecutionFailedOutcome>;
export type ExecutionFailedOutcomeOutput = zod.output<
  typeof ExecutionFailedOutcome
>;

export const ExecutionSkippedOutcome = zod.object({
  kind: zod.enum(["skipped"]),
  reason: zod
    .string()
    .describe(
      "Why the cell did not evaluate. The string is open. This protocol\ndefines `upstream-failed`, a cell it depends on did not produce\nits value because it raised or could not resolve a reference,\n`upstream-stopped`, a cell it depends on stopped the cycle on\npurpose, and `superseded`, a later execution of the same cell\nreplaced this one before it started because the cell's source\nchanged while it waited. Clients show unrecognized reasons as\nskipped, with the message.\n",
    ),
  message: zod
    .string()
    .describe("Why the cell did not run, to show in place of its output."),
  related: zod
    .array(Related)
    .describe("The cells involved, the cause first and this cell last."),
});

export type ExecutionSkippedOutcome = zod.input<typeof ExecutionSkippedOutcome>;
export type ExecutionSkippedOutcomeOutput = zod.output<
  typeof ExecutionSkippedOutcome
>;

export const ExecutionOutcome = zod
  .union([
    SucceededOutcome,
    ExecutionFailedOutcome,
    CancelledOutcome,
    ExecutionSkippedOutcome,
  ])
  .describe(
    "How an execution ended, tagged on `kind`. A `succeeded` execution\nevaluated its code without raising, and what it showed is its\n`output` item. A `failed` execution carries the error that ended it.\nA `cancelled` execution was stopped before or while it ran.\nA `skipped` execution did not evaluate because of another cell; it\nhas no value and binds no variables. Other kinds are defined by\nlater versions of this protocol.\n",
  );

export type ExecutionOutcome = zod.input<typeof ExecutionOutcome>;
export type ExecutionOutcomeOutput = zod.output<typeof ExecutionOutcome>;

export const revisionUpdateMin = 0;

export const Revision = zod
  .object({
    execution_id: ExecutionId.describe(
      "The execution whose evaluation produced the value. Usually the variable's `execution_id`, and earlier when the runtime carried the value forward.",
    ),
    update: zod
      .int()
      .min(revisionUpdateMin)
      .describe(
        "How many times the value has been updated since it was produced. Zero at binding.",
      ),
  })
  .describe(
    "A variable's value at a point in time. Two revisions are equal\nwhen `execution_id` and `update` are equal. Clients compare\nrevisions for equality.\n",
  );

export type Revision = zod.input<typeof Revision>;
export type RevisionOutput = zod.output<typeof Revision>;

export const ExecutionCompleted = zod.object({
  status: zod.enum(["completed"]),
  started_at: zod
    .union([Timestamp, zod.null()])
    .describe(
      "When the code started executing. Null if the execution never started or the start time of a restored result is unknown.",
    ),
  completed_at: zod
    .union([Timestamp, zod.null()])
    .describe(
      "When the execution ended. Null for a restored result whose store does not record it.",
    ),
  outcome: ExecutionOutcome,
  depends_on: zod
    .record(zod.string(), zod.union([Revision, zod.null()]))
    .describe(
      "The variable revisions this result is valid against, keyed by name. Null for a name no retained cell execution had bound. Stamped as the execution ends.",
    ),
});

export type ExecutionCompleted = zod.input<typeof ExecutionCompleted>;
export type ExecutionCompletedOutput = zod.output<typeof ExecutionCompleted>;

export const ExecutionState = zod
  .union([ExecutionQueued, ExecutionRunning, ExecutionCompleted])
  .describe(
    "Where an execution is in its lifecycle, tagged on `status`. An\nexecution is `queued` until it starts, `running` while code\nexecutes, and `completed` once it has ended with its `outcome`.\n",
  );

export type ExecutionState = zod.input<typeof ExecutionState>;
export type ExecutionStateOutput = zod.output<typeof ExecutionState>;

export const Execution = zod
  .object({
    id: ExecutionId,
    run_id: zod
      .union([RunId, zod.null()])
      .describe(
        "The run that owns this execution. Every live execution belongs to exactly one run. May name a run the host has dropped. Null only for a restored result whose run is unknown.",
      ),
    runtime_id: zod
      .union([RuntimeId, zod.null()])
      .describe(
        "The runtime that produced this execution. Live while that runtime is the notebook's and has not ended. Null when the producer is unknown.",
      ),
    caused_by_id: zod
      .union([ExecutionId, zod.null()])
      .describe(
        "The execution in the same run whose code was running when this one was scheduled, such as scratch code that ran a cell, set a UI element's value, or wrote state, and the cells that reacted to it. Null for an execution a client requested and for the cells that reacted to one.",
      ),
    cell_id: zod
      .union([CellId, zod.null()])
      .describe(
        "The cell this execution belongs to. Null for a scratch execution, which evaluates the code in its run's `origin`.",
      ),
    code_fingerprint: CodeFingerprint.describe(
      "Fingerprint of the code the execution evaluates. Fixed when the execution is published, while it is still queued.",
    ),
    created_at: zod
      .union([Timestamp, zod.null()])
      .describe(
        "When the runtime scheduled this execution. Null for a restored result, whose timing is unknown.",
      ),
    state: ExecutionState,
  })
  .describe(
    "One cell evaluated within a run, or scratch code evaluated once.\nIt moves through `queued`, `running`, and `completed`, and ends with\none outcome. Side effects belong to the execution whose context\nproduced them, and items can arrive after completion while the\nexecution remains retained. Each new input belongs to a running\nexecution. Input calls from completed or removed executions raise\n`EOFError` in the calling code. A scratch execution has no cell and\nevaluates the code in its run's `origin`.\n",
  );

export type Execution = zod.input<typeof Execution>;
export type ExecutionOutput = zod.output<typeof Execution>;

export const ExecutionMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    execution: Execution,
  })
  .describe("The data of the `execution` event. The execution as it now is.");

export type ExecutionMessage = zod.input<typeof ExecutionMessage>;
export type ExecutionMessageOutput = zod.output<typeof ExecutionMessage>;

export const ExecutionEvent = zod
  .object({
    event: zod.enum(["execution"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: ExecutionMessage,
  })
  .describe("The `execution` event, carried by the notebook stream.");

export type ExecutionEvent = zod.input<typeof ExecutionEvent>;
export type ExecutionEventOutput = zod.output<typeof ExecutionEvent>;

export const ItemId = zod
  .string()
  .min(1)
  .describe(
    "Identifies an output, console, input, or variable item uniquely within the host. Sending an item again with the same id replaces it.",
  );

export type ItemId = zod.input<typeof ItemId>;
export type ItemIdOutput = zod.output<typeof ItemId>;

export const Output = zod
  .object({
    id: ItemId,
    execution_id: ExecutionId,
    media: zod
      .union([Media, zod.null()])
      .describe(
        "The output as last rendered. Null when the code set it to nothing or cleared it.",
      ),
  })
  .describe(
    "What an execution's code shows as its result, such as the value of\na cell's last expression. An execution has at most one, published\nonce the code first sets it. A producer replaces it by sending it\nagain with the same id, including after the execution completes,\nand it is removed with its execution.\n",
  );

export type Output = zod.input<typeof Output>;
export type OutputOutput = zod.output<typeof Output>;

export const OutputMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    output: Output,
  })
  .describe("The data of the `output` event. The output as it now is.");

export type OutputMessage = zod.input<typeof OutputMessage>;
export type OutputMessageOutput = zod.output<typeof OutputMessage>;

export const OutputEvent = zod
  .object({
    event: zod.enum(["output"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: OutputMessage,
  })
  .describe("The `output` event, carried by the notebook stream.");

export type OutputEvent = zod.input<typeof OutputEvent>;
export type OutputEventOutput = zod.output<typeof OutputEvent>;

export const ConsoleText = zod.object({
  kind: zod.enum(["text"]),
  stream: zod
    .enum(["stdout", "stderr"])
    .describe("Which stream the text went to."),
  text: zod.string().describe("The text, exactly as written."),
});

export type ConsoleText = zod.input<typeof ConsoleText>;
export type ConsoleTextOutput = zod.output<typeof ConsoleText>;

export const ConsoleMedia = zod.object({
  kind: zod.enum(["media"]),
  media: Media.describe(
    "Something rendered into the console, such as a figure from `plt.show()` or a formatted traceback.",
  ),
});

export type ConsoleMedia = zod.input<typeof ConsoleMedia>;
export type ConsoleMediaOutput = zod.output<typeof ConsoleMedia>;

export const ConsoleContent = zod.union([ConsoleText, ConsoleMedia]);

export type ConsoleContent = zod.input<typeof ConsoleContent>;
export type ConsoleContentOutput = zod.output<typeof ConsoleContent>;

export const consoleSeqMin = 0;

export const Console = zod
  .object({
    id: ItemId,
    execution_id: ExecutionId,
    seq: zod
      .int()
      .min(consoleSeqMin)
      .describe(
        "Position among the execution's console and input items, increasing in the order they were produced.",
      ),
    content: ConsoleContent.describe("What was written, tagged on `kind`."),
  })
  .describe(
    "One entry in an execution's console, which is text written to\nstdout or stderr, or media rendered among it. A producer replaces\nan entry by sending it again with the same id, and entries are\nremoved with their execution.\n",
  );

export type Console = zod.input<typeof Console>;
export type ConsoleOutput = zod.output<typeof Console>;

export const ConsoleMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    console: Console,
  })
  .describe("The data of the `console` event. The console as it now is.");

export type ConsoleMessage = zod.input<typeof ConsoleMessage>;
export type ConsoleMessageOutput = zod.output<typeof ConsoleMessage>;

export const ConsoleEvent = zod
  .object({
    event: zod.enum(["console"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: ConsoleMessage,
  })
  .describe("The `console` event, carried by the notebook stream.");

export type ConsoleEvent = zod.input<typeof ConsoleEvent>;
export type ConsoleEventOutput = zod.output<typeof ConsoleEvent>;

export const InputStatus = zod
  .enum(["pending", "answered", "cancelled"])
  .describe(
    "An input starts `pending` while it waits for an answer. It becomes\n`answered` when the host accepts a reply for delivery, or `cancelled`\nwhen the host ends the wait while input is still pending. Both\n`answered` and `cancelled` are final. An answered input stays\nanswered if execution later fails before consuming the value.\n",
  );

export type InputStatus = zod.input<typeof InputStatus>;
export type InputStatusOutput = zod.output<typeof InputStatus>;

export const inputSeqMin = 0;

export const Input = zod
  .object({
    id: ItemId.describe(
      "Identifies this prompt uniquely across executions and runtime restarts.",
    ),
    execution_id: ExecutionId,
    seq: zod
      .int()
      .min(inputSeqMin)
      .describe(
        "Position among the execution's console and input items, increasing in production order.",
      ),
    prompt: zod.string().describe("The prompt to display, which may be empty."),
    password: zod
      .boolean()
      .describe("Whether clients must obscure the value as it is entered."),
    status: InputStatus,
  })
  .describe(
    "A running execution's request for a line of text. Its identity,\nexecution, prompt, password flag, and position stay fixed while\nits status tracks the request. The record remains with its\nexecution after it is answered or cancelled. Submitted answers\ntravel through the reply endpoint to the runtime.\n",
  );

export type Input = zod.input<typeof Input>;
export type InputOutput = zod.output<typeof Input>;

export const InputMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    input: Input,
  })
  .describe("The data of the `input` event. The input as it now is.");

export type InputMessage = zod.input<typeof InputMessage>;
export type InputMessageOutput = zod.output<typeof InputMessage>;

export const InputEvent = zod
  .object({
    event: zod.enum(["input"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: InputMessage,
  })
  .describe("The `input` event, carried by the notebook stream.");

export type InputEvent = zod.input<typeof InputEvent>;
export type InputEventOutput = zod.output<typeof InputEvent>;

export const Variable = zod
  .object({
    id: ItemId,
    execution_id: ExecutionId.describe("The execution that bound the name."),
    name: zod.string().describe("The name in the namespace."),
    revision: Revision,
    type: zod
      .union([zod.string(), zod.null()])
      .describe(
        "The runtime's label for the value's type. A host may leave it null.",
      ),
    preview: zod
      .union([zod.string(), zod.null()])
      .describe("A short rendering of the value. A host may leave it null."),
  })
  .describe(
    "A name a cell's execution bound in the notebook's namespace, with\nthe revision of its value. The execution binds it as it ends, and\nthe item is removed when the name is unbound or the execution retires. An update, as when a\nstate setter runs or a UI element's value changes, advances the revision\nwithout binding again, and the producer sends the item again with\nthe same id. Hosts publish a cell execution's variables before its\n`completed` status, and remove its bindings before publishing the cell's next execution. A scratch execution's\nnames live only while it runs, so it publishes no variables.\n",
  );

export type Variable = zod.input<typeof Variable>;
export type VariableOutput = zod.output<typeof Variable>;

export const VariableMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    variable: Variable,
  })
  .describe("The data of the `variable` event. The variable as it now is.");

export type VariableMessage = zod.input<typeof VariableMessage>;
export type VariableMessageOutput = zod.output<typeof VariableMessage>;

export const VariableEvent = zod
  .object({
    event: zod.enum(["variable"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: VariableMessage,
  })
  .describe("The `variable` event, carried by the notebook stream.");

export type VariableEvent = zod.input<typeof VariableEvent>;
export type VariableEventOutput = zod.output<typeof VariableEvent>;

export const CellDiagnostic = zod.object({
  source: zod.string().describe("Analyzer that defines the kind."),
  kind: zod.string().describe("Identifier scoped to the source."),
  severity: zod.enum(["error", "warning", "information", "hint"]),
  message: zod.string(),
  range: zod
    .union([Range, zod.null()])
    .describe(
      "Span in this cell, or null for a whole-cell finding or unknown location.",
    ),
  related: zod.array(Related),
});

export type CellDiagnostic = zod.input<typeof CellDiagnostic>;
export type CellDiagnosticOutput = zod.output<typeof CellDiagnostic>;

export const CellAnalysis = zod
  .object({
    defs: zod.array(zod.string()).describe("Names this cell defines."),
    refs: zod
      .array(zod.string())
      .describe("Names this cell reads from other cells."),
    parents: zod
      .array(CellId)
      .optional()
      .describe(
        "Cell IDs of the direct dependencies in this revision. An empty list means no parents. Omitted when the host does not provide the graph.",
      ),
    diagnostics: zod
      .array(CellDiagnostic)
      .describe(
        "Diagnostics about the code. Only an `error` affects scheduling. `multiple-definitions` lists the definers in `related`, each `range` at its definition; `cycle-dependencies` lists the cycle. Both are reported on every cell involved, differing only in `range`. Every other kind belongs to the analyzer named in `source`.",
      ),
  })
  .describe(
    "The definitions, references, direct dependencies, and diagnostics for one cell at this document revision.",
  );

export type CellAnalysis = zod.input<typeof CellAnalysis>;
export type CellAnalysisOutput = zod.output<typeof CellAnalysis>;

export const Analysis = zod
  .object({
    notebook_id: NotebookId.describe("The notebook this analysis belongs to."),
    document_etag: Etag.describe(
      "The document revision this analysis describes. Equal to the document's `etag` while the analysis is current.",
    ),
    cells: zod
      .record(zod.string(), CellAnalysis)
      .describe("Every cell of that revision, by id."),
  })
  .describe(
    "What a document's cells imply, computed together over one\nrevision of the document so that cross-cell errors agree. One\nper notebook, and removed with it. It follows the document it\ndescribes, and `document_etag` says which revision that is.\n",
  );

export type Analysis = zod.input<typeof Analysis>;
export type AnalysisOutput = zod.output<typeof Analysis>;

export const AnalysisMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    analysis: Analysis,
  })
  .describe("The data of the `analysis` event. The analysis as it now is.");

export type AnalysisMessage = zod.input<typeof AnalysisMessage>;
export type AnalysisMessageOutput = zod.output<typeof AnalysisMessage>;

export const AnalysisEvent = zod
  .object({
    event: zod.enum(["analysis"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: AnalysisMessage,
  })
  .describe("The `analysis` event, carried by the notebook stream.");

export type AnalysisEvent = zod.input<typeof AnalysisEvent>;
export type AnalysisEventOutput = zod.output<typeof AnalysisEvent>;

export const ModelId = zod
  .string()
  .min(1)
  .describe(
    "Identifies one model. The runtime assigns it when the model is constructed, and no later model in the notebook receives the same id, including after a runtime restart. Opaque: clients compare ids and never parse them.",
  );

export type ModelId = zod.input<typeof ModelId>;
export type ModelIdOutput = zod.output<typeof ModelId>;

export const JsonValue = zod.json();

export type JsonValue = zod.input<typeof JsonValue>;
export type JsonValueOutput = zod.output<typeof JsonValue>;

export const Model = zod
  .object({
    id: ModelId,
    contract: zod
      .string()
      .min(1)
      .describe(
        "Names the published definition of this model's `config`, `state`, and functions, such as `marimo.ui.slider.v1`. Producers use a namespace they control and a major version. Clients keep a model whose contract they do not recognize and do not write to it.",
      ),
    config: zod
      .record(zod.string(), JsonValue)
      .describe(
        "What the model was constructed with, as its contract defines. Clients cannot write it.",
      ),
    state: zod
      .record(zod.string(), JsonValue)
      .describe(
        "The model's current state, as its contract defines. Clients request changes with `model.update`.",
      ),
  })
  .describe(
    "The state of one widget, which exists whether or not a client is\nshowing it. A host retains one record per model and removes it with\nthe execution that last reported it, or when the runtime stops. The\noutput of an execution refers to a model by id.\n",
  );

export type Model = zod.input<typeof Model>;
export type ModelOutput = zod.output<typeof Model>;

export const ModelMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    model: Model,
  })
  .describe("The data of the `model` event. The model as it now is.");

export type ModelMessage = zod.input<typeof ModelMessage>;
export type ModelMessageOutput = zod.output<typeof ModelMessage>;

export const ModelEvent = zod
  .object({
    event: zod.enum(["model"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: ModelMessage,
  })
  .describe("The `model` event, carried by the notebook stream.");

export type ModelEvent = zod.input<typeof ModelEvent>;
export type ModelEventOutput = zod.output<typeof ModelEvent>;

export const BreakpointLine = zod.int().min(1);

export type BreakpointLine = zod.input<typeof BreakpointLine>;
export type BreakpointLineOutput = zod.output<typeof BreakpointLine>;

export const Breakpoints = zod
  .object({
    cells: zod
      .record(CellId, zod.array(BreakpointLine))
      .describe("One-based breakpoint lines by cell id."),
  })
  .describe(
    "The loaded notebook's breakpoint set. Each runtime starts with the notebook's current set.",
  );

export type Breakpoints = zod.input<typeof Breakpoints>;
export type BreakpointsOutput = zod.output<typeof Breakpoints>;

export const MarimoBreakpointsMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    "marimo.breakpoints": Breakpoints,
  })
  .describe(
    "The data of the `marimo.breakpoints` event. The marimo.breakpoints as it now is.",
  );

export type MarimoBreakpointsMessage = zod.input<
  typeof MarimoBreakpointsMessage
>;
export type MarimoBreakpointsMessageOutput = zod.output<
  typeof MarimoBreakpointsMessage
>;

export const MarimoBreakpointsEvent = zod
  .object({
    event: zod.enum(["marimo.breakpoints"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: MarimoBreakpointsMessage,
  })
  .describe("The `marimo.breakpoints` event, carried by the notebook stream.");

export type MarimoBreakpointsEvent = zod.input<typeof MarimoBreakpointsEvent>;
export type MarimoBreakpointsEventOutput = zod.output<
  typeof MarimoBreakpointsEvent
>;

export const ConfigurationSource = zod.object({
  id: zod.string(),
  label: zod.string(),
  writable: zod.boolean(),
});

export type ConfigurationSource = zod.input<typeof ConfigurationSource>;
export type ConfigurationSourceOutput = zod.output<typeof ConfigurationSource>;

export const ConfigurationOrigin = zod.object({
  path: zod.array(zod.string()),
  source_id: zod.string(),
});

export type ConfigurationOrigin = zod.input<typeof ConfigurationOrigin>;
export type ConfigurationOriginOutput = zod.output<typeof ConfigurationOrigin>;

export const Configuration = zod.object({
  effective_config: zod.record(zod.string(), JsonValue),
  source_values: zod.record(zod.string(), zod.record(zod.string(), JsonValue)),
  sources: zod.array(ConfigurationSource),
  provenance: zod.array(ConfigurationOrigin),
});

export type Configuration = zod.input<typeof Configuration>;
export type ConfigurationOutput = zod.output<typeof Configuration>;

export const MarimoConfigurationMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    "marimo.configuration": Configuration,
  })
  .describe(
    "The data of the `marimo.configuration` event. The marimo.configuration as it now is.",
  );

export type MarimoConfigurationMessage = zod.input<
  typeof MarimoConfigurationMessage
>;
export type MarimoConfigurationMessageOutput = zod.output<
  typeof MarimoConfigurationMessage
>;

export const MarimoConfigurationEvent = zod
  .object({
    event: zod.enum(["marimo.configuration"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: MarimoConfigurationMessage,
  })
  .describe(
    "The `marimo.configuration` event, carried by the notebook stream.",
  );

export type MarimoConfigurationEvent = zod.input<
  typeof MarimoConfigurationEvent
>;
export type MarimoConfigurationEventOutput = zod.output<
  typeof MarimoConfigurationEvent
>;

export const Custom = zod
  .object({
    type: zod
      .string()
      .min(1)
      .describe(
        "A namespaced event type under a namespace the producer controls, such as `marimo.pair.agent-message`. Clients ignore types they do not recognize while retaining the stream cursor.",
      ),
    data: JsonValue.describe(
      "Any JSON value, including null. The producer defines its schema and consumers of the type validate it.",
    ),
  })
  .describe(
    "A notebook occurrence with a producer-defined payload. It is replayed\nwhile event history is retained. Delivery is limited to live events\nand replay on the notebook stream, with `run_id` omitted from the\nstream's filters. The notebook is identified by the stream.\n",
  );

export type Custom = zod.input<typeof Custom>;
export type CustomOutput = zod.output<typeof Custom>;

export const CustomMessage = zod
  .object({
    custom: Custom,
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.describe(
      "When the host published this event. Preserved on replay.",
    ),
  })
  .describe(
    "The data of a `custom` event. This envelope is standardized; the custom type and payload are defined by their producer.",
  );

export type CustomMessage = zod.input<typeof CustomMessage>;
export type CustomMessageOutput = zod.output<typeof CustomMessage>;

export const CustomEvent = zod
  .object({
    event: zod.enum(["custom"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: CustomMessage,
  })
  .describe("The `custom` event, carried by the notebook stream.");

export type CustomEvent = zod.input<typeof CustomEvent>;
export type CustomEventOutput = zod.output<typeof CustomEvent>;

export const ModelUpdateRequested = zod
  .object({
    id: ModelId,
    state: zod.record(zod.string(), JsonValue).optional(),
  })
  .describe(
    "An accepted write with the complete state object submitted by the caller.",
  );

export type ModelUpdateRequested = zod.input<typeof ModelUpdateRequested>;
export type ModelUpdateRequestedOutput = zod.output<
  typeof ModelUpdateRequested
>;

export const ModelUpdateRequestedMessage = zod
  .object({
    request: ModelUpdateRequested,
    request_id: zod
      .string()
      .describe("The idempotency key of the request that caused this event."),
    time: Timestamp.describe(
      "When the host published this event. Preserved on replay.",
    ),
  })
  .describe("The data of a `model.update.requested` event.");

export type ModelUpdateRequestedMessage = zod.input<
  typeof ModelUpdateRequestedMessage
>;
export type ModelUpdateRequestedMessageOutput = zod.output<
  typeof ModelUpdateRequestedMessage
>;

export const ModelUpdateRequestedEvent = zod
  .object({
    event: zod.enum(["model.update.requested"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: ModelUpdateRequestedMessage,
  })
  .describe(
    "The `model.update.requested` event, carried by the notebook stream.",
  );

export type ModelUpdateRequestedEvent = zod.input<
  typeof ModelUpdateRequestedEvent
>;
export type ModelUpdateRequestedEventOutput = zod.output<
  typeof ModelUpdateRequestedEvent
>;

export const ModelOutcome = zod
  .enum(["applied", "failed"])
  .describe(
    "Whether the runtime applied a state change. `applied` carries the state as requested. `failed` carries the state the runtime still holds for the same members, and nothing changed.",
  );

export type ModelOutcome = zod.input<typeof ModelOutcome>;
export type ModelOutcomeOutput = zod.output<typeof ModelOutcome>;

export const ModelUpdate = zod
  .object({
    id: ModelId,
    outcome: ModelOutcome,
    state: zod
      .record(zod.string(), JsonValue)
      .describe("The confirmed values of the members named by the write."),
  })
  .describe(
    "The outcome of one write. If state changed, the host first publishes\nthe full model record with the same request key, when present.\n",
  );

export type ModelUpdate = zod.input<typeof ModelUpdate>;
export type ModelUpdateOutput = zod.output<typeof ModelUpdate>;

export const ModelUpdateMessage = zod
  .object({
    update: ModelUpdate,
    request_id: zod
      .string()
      .optional()
      .describe("The idempotency key of the request that caused this event."),
    time: Timestamp.describe(
      "When the host published this event. Preserved on replay.",
    ),
  })
  .describe("The data of a `model.update` event.");

export type ModelUpdateMessage = zod.input<typeof ModelUpdateMessage>;
export type ModelUpdateMessageOutput = zod.output<typeof ModelUpdateMessage>;

export const ModelUpdateEvent = zod
  .object({
    event: zod.enum(["model.update"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: ModelUpdateMessage,
  })
  .describe("The `model.update` event, carried by the notebook stream.");

export type ModelUpdateEvent = zod.input<typeof ModelUpdateEvent>;
export type ModelUpdateEventOutput = zod.output<typeof ModelUpdateEvent>;

export const ModelSendRequested = zod
  .object({
    id: ModelId,
    message: JsonValue.optional(),
    buffers: zod
      .array(zod.string())
      .optional()
      .describe(
        "Binary data that accompanies the message, each base64-encoded.",
      ),
  })
  .describe(
    "An accepted send with the original message and any supplied buffers. RPC calls include the function name and complete args object.",
  );

export type ModelSendRequested = zod.input<typeof ModelSendRequested>;
export type ModelSendRequestedOutput = zod.output<typeof ModelSendRequested>;

export const ModelSendRequestedMessage = zod
  .object({
    request: ModelSendRequested,
    request_id: zod
      .string()
      .describe("The idempotency key of the request that caused this event."),
    time: Timestamp.describe(
      "When the host published this event. Preserved on replay.",
    ),
  })
  .describe("The data of a `model.send.requested` event.");

export type ModelSendRequestedMessage = zod.input<
  typeof ModelSendRequestedMessage
>;
export type ModelSendRequestedMessageOutput = zod.output<
  typeof ModelSendRequestedMessage
>;

export const ModelSendRequestedEvent = zod
  .object({
    event: zod.enum(["model.send.requested"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: ModelSendRequestedMessage,
  })
  .describe(
    "The `model.send.requested` event, carried by the notebook stream.",
  );

export type ModelSendRequestedEvent = zod.input<typeof ModelSendRequestedEvent>;
export type ModelSendRequestedEventOutput = zod.output<
  typeof ModelSendRequestedEvent
>;

export const ModelPayload = zod
  .object({
    id: ModelId,
    payload: JsonValue.describe(
      "What the runtime sent, defined by the message contract it names. Hosts deliver it without reading it.",
    ),
    buffers: zod
      .array(zod.string())
      .optional()
      .describe(
        "Binary data that accompanies the message, each base64-encoded.",
      ),
  })
  .describe(
    "One message from the runtime to the views of a model. It is replayed\nwhile event history is retained and never appears in a snapshot.\n",
  );

export type ModelPayload = zod.input<typeof ModelPayload>;
export type ModelPayloadOutput = zod.output<typeof ModelPayload>;

export const ModelPayloadMessage = zod
  .object({
    message: ModelPayload,
    request_id: zod
      .string()
      .optional()
      .describe("The idempotency key of the request that caused this event."),
    time: Timestamp.describe(
      "When the host published this event. Preserved on replay.",
    ),
  })
  .describe("The data of a `model.message` event.");

export type ModelPayloadMessage = zod.input<typeof ModelPayloadMessage>;
export type ModelPayloadMessageOutput = zod.output<typeof ModelPayloadMessage>;

export const ModelPayloadEvent = zod
  .object({
    event: zod.enum(["model.message"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: ModelPayloadMessage,
  })
  .describe("The `model.message` event, carried by the notebook stream.");

export type ModelPayloadEvent = zod.input<typeof ModelPayloadEvent>;
export type ModelPayloadEventOutput = zod.output<typeof ModelPayloadEvent>;

export const ProjectRemovedMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    id: ProjectId,
  })
  .describe(
    "The data of the `project.removed` event. The id of the project to delete from the client's view.",
  );

export type ProjectRemovedMessage = zod.input<typeof ProjectRemovedMessage>;
export type ProjectRemovedMessageOutput = zod.output<
  typeof ProjectRemovedMessage
>;

export const ProjectRemovedEvent = zod
  .object({
    event: zod.enum(["project.removed"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: ProjectRemovedMessage,
  })
  .describe("The `project.removed` event, carried by the catalog stream.");

export type ProjectRemovedEvent = zod.input<typeof ProjectRemovedEvent>;
export type ProjectRemovedEventOutput = zod.output<typeof ProjectRemovedEvent>;

export const NotebookRemovedMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    id: NotebookId,
  })
  .describe(
    "The data of the `notebook.removed` event. The id of the notebook to delete from the client's view. Clients also discard the notebook's document and cells.",
  );

export type NotebookRemovedMessage = zod.input<typeof NotebookRemovedMessage>;
export type NotebookRemovedMessageOutput = zod.output<
  typeof NotebookRemovedMessage
>;

export const NotebookRemovedEvent = zod
  .object({
    event: zod.enum(["notebook.removed"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: NotebookRemovedMessage,
  })
  .describe(
    "The `notebook.removed` event, carried by the catalog and notebook streams.",
  );

export type NotebookRemovedEvent = zod.input<typeof NotebookRemovedEvent>;
export type NotebookRemovedEventOutput = zod.output<
  typeof NotebookRemovedEvent
>;

export const CellRemovedMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    id: CellId,
  })
  .describe(
    "The data of the `cell.removed` event. The id of the cell to delete from the client's view.",
  );

export type CellRemovedMessage = zod.input<typeof CellRemovedMessage>;
export type CellRemovedMessageOutput = zod.output<typeof CellRemovedMessage>;

export const CellRemovedEvent = zod
  .object({
    event: zod.enum(["cell.removed"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: CellRemovedMessage,
  })
  .describe("The `cell.removed` event, carried by the notebook stream.");

export type CellRemovedEvent = zod.input<typeof CellRemovedEvent>;
export type CellRemovedEventOutput = zod.output<typeof CellRemovedEvent>;

export const RuntimeRemovedMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    id: RuntimeId,
  })
  .describe(
    "The data of the `runtime.removed` event. The id of the runtime to delete from the client's view.",
  );

export type RuntimeRemovedMessage = zod.input<typeof RuntimeRemovedMessage>;
export type RuntimeRemovedMessageOutput = zod.output<
  typeof RuntimeRemovedMessage
>;

export const RuntimeRemovedEvent = zod
  .object({
    event: zod.enum(["runtime.removed"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: RuntimeRemovedMessage,
  })
  .describe(
    "The `runtime.removed` event, carried by the catalog and notebook streams.",
  );

export type RuntimeRemovedEvent = zod.input<typeof RuntimeRemovedEvent>;
export type RuntimeRemovedEventOutput = zod.output<typeof RuntimeRemovedEvent>;

export const AttachmentRemovedMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    id: AttachmentId,
  })
  .describe(
    "The data of the `attachment.removed` event. The id of the attachment to delete from the client's view.",
  );

export type AttachmentRemovedMessage = zod.input<
  typeof AttachmentRemovedMessage
>;
export type AttachmentRemovedMessageOutput = zod.output<
  typeof AttachmentRemovedMessage
>;

export const AttachmentRemovedEvent = zod
  .object({
    event: zod.enum(["attachment.removed"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: AttachmentRemovedMessage,
  })
  .describe(
    "The `attachment.removed` event, carried by the catalog and notebook streams.",
  );

export type AttachmentRemovedEvent = zod.input<typeof AttachmentRemovedEvent>;
export type AttachmentRemovedEventOutput = zod.output<
  typeof AttachmentRemovedEvent
>;

export const RunRemovedMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    id: RunId,
  })
  .describe(
    "The data of the `run.removed` event. The id of the run to delete from the client's view.",
  );

export type RunRemovedMessage = zod.input<typeof RunRemovedMessage>;
export type RunRemovedMessageOutput = zod.output<typeof RunRemovedMessage>;

export const RunRemovedEvent = zod
  .object({
    event: zod.enum(["run.removed"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: RunRemovedMessage,
  })
  .describe("The `run.removed` event, carried by the notebook stream.");

export type RunRemovedEvent = zod.input<typeof RunRemovedEvent>;
export type RunRemovedEventOutput = zod.output<typeof RunRemovedEvent>;

export const ExecutionRemovedMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    id: ExecutionId,
  })
  .describe(
    "The data of the `execution.removed` event. The id of the execution to delete from the client's view. Clients also discard every item with that `execution_id`.",
  );

export type ExecutionRemovedMessage = zod.input<typeof ExecutionRemovedMessage>;
export type ExecutionRemovedMessageOutput = zod.output<
  typeof ExecutionRemovedMessage
>;

export const ExecutionRemovedEvent = zod
  .object({
    event: zod.enum(["execution.removed"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: ExecutionRemovedMessage,
  })
  .describe("The `execution.removed` event, carried by the notebook stream.");

export type ExecutionRemovedEvent = zod.input<typeof ExecutionRemovedEvent>;
export type ExecutionRemovedEventOutput = zod.output<
  typeof ExecutionRemovedEvent
>;

export const ConsoleRemovedMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    id: ItemId,
  })
  .describe(
    "The data of the `console.removed` event. The id of the console to delete from the client's view.",
  );

export type ConsoleRemovedMessage = zod.input<typeof ConsoleRemovedMessage>;
export type ConsoleRemovedMessageOutput = zod.output<
  typeof ConsoleRemovedMessage
>;

export const ConsoleRemovedEvent = zod
  .object({
    event: zod.enum(["console.removed"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: ConsoleRemovedMessage,
  })
  .describe("The `console.removed` event, carried by the notebook stream.");

export type ConsoleRemovedEvent = zod.input<typeof ConsoleRemovedEvent>;
export type ConsoleRemovedEventOutput = zod.output<typeof ConsoleRemovedEvent>;

export const VariableRemovedMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    id: ItemId,
  })
  .describe(
    "The data of the `variable.removed` event. The id of the variable to delete from the client's view.",
  );

export type VariableRemovedMessage = zod.input<typeof VariableRemovedMessage>;
export type VariableRemovedMessageOutput = zod.output<
  typeof VariableRemovedMessage
>;

export const VariableRemovedEvent = zod
  .object({
    event: zod.enum(["variable.removed"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: VariableRemovedMessage,
  })
  .describe("The `variable.removed` event, carried by the notebook stream.");

export type VariableRemovedEvent = zod.input<typeof VariableRemovedEvent>;
export type VariableRemovedEventOutput = zod.output<
  typeof VariableRemovedEvent
>;

export const ModelRemovedMessage = zod
  .object({
    request_id: zod
      .string()
      .optional()
      .describe(
        "The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress.",
      ),
    time: Timestamp.optional().describe(
      "When the host published this event. Present on live and replayed events; omitted on snapshots.",
    ),
    id: ModelId,
  })
  .describe(
    "The data of the `model.removed` event. The id of the model to delete from the client's view.",
  );

export type ModelRemovedMessage = zod.input<typeof ModelRemovedMessage>;
export type ModelRemovedMessageOutput = zod.output<typeof ModelRemovedMessage>;

export const ModelRemovedEvent = zod
  .object({
    event: zod.enum(["model.removed"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: ModelRemovedMessage,
  })
  .describe("The `model.removed` event, carried by the notebook stream.");

export type ModelRemovedEvent = zod.input<typeof ModelRemovedEvent>;
export type ModelRemovedEventOutput = zod.output<typeof ModelRemovedEvent>;

export const ResetEvent = zod
  .object({
    event: zod.enum(["reset"]),
    id: zod
      .string()
      .min(1)
      .optional()
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: zod.object({}),
  })
  .describe("The `reset` event, carried by every stream.");

export type ResetEvent = zod.input<typeof ResetEvent>;
export type ResetEventOutput = zod.output<typeof ResetEvent>;

export const ReadyEvent = zod
  .object({
    event: zod.enum(["ready"]),
    id: zod
      .string()
      .min(1)
      .describe("The resume cursor. Omitted on snapshot and reset events."),
    data: zod.object({}),
  })
  .describe("The `ready` event, carried by every stream.");

export type ReadyEvent = zod.input<typeof ReadyEvent>;
export type ReadyEventOutput = zod.output<typeof ReadyEvent>;

export const Event = zod
  .union([
    HostEvent,
    ProjectEvent,
    NotebookEvent,
    DocumentEvent,
    CellEvent,
    RuntimeEvent,
    AttachmentEvent,
    RunEvent,
    ExecutionEvent,
    OutputEvent,
    ConsoleEvent,
    InputEvent,
    VariableEvent,
    AnalysisEvent,
    ModelEvent,
    MarimoBreakpointsEvent,
    MarimoConfigurationEvent,
    CustomEvent,
    ModelUpdateRequestedEvent,
    ModelUpdateEvent,
    ModelSendRequestedEvent,
    ModelPayloadEvent,
    ProjectRemovedEvent,
    NotebookRemovedEvent,
    CellRemovedEvent,
    RuntimeRemovedEvent,
    AttachmentRemovedEvent,
    RunRemovedEvent,
    ExecutionRemovedEvent,
    ConsoleRemovedEvent,
    VariableRemovedEvent,
    ModelRemovedEvent,
    ResetEvent,
    ReadyEvent,
  ])
  .describe(
    "A record, removal, or control message from a host stream. The data is decoded JSON. Snapshot records and reset events omit the cursor, and ready and live events carry it. Unknown event names belong to later versions or host extensions.",
  );

export type Event = zod.input<typeof Event>;
export type EventOutput = zod.output<typeof Event>;

export const CatalogStreamEvent = zod
  .union([
    HostEvent,
    ProjectEvent,
    NotebookEvent,
    RuntimeEvent,
    AttachmentEvent,
    ProjectRemovedEvent,
    NotebookRemovedEvent,
    RuntimeRemovedEvent,
    AttachmentRemovedEvent,
    ResetEvent,
    ReadyEvent,
  ])
  .describe("Any event the catalog stream carries.");

export type CatalogStreamEvent = zod.input<typeof CatalogStreamEvent>;
export type CatalogStreamEventOutput = zod.output<typeof CatalogStreamEvent>;

export const NotebookStreamEvent = zod
  .union([
    NotebookEvent,
    DocumentEvent,
    CellEvent,
    RuntimeEvent,
    AttachmentEvent,
    RunEvent,
    ExecutionEvent,
    OutputEvent,
    ConsoleEvent,
    InputEvent,
    VariableEvent,
    AnalysisEvent,
    ModelEvent,
    MarimoBreakpointsEvent,
    MarimoConfigurationEvent,
    CustomEvent,
    ModelUpdateRequestedEvent,
    ModelUpdateEvent,
    ModelSendRequestedEvent,
    ModelPayloadEvent,
    NotebookRemovedEvent,
    CellRemovedEvent,
    RuntimeRemovedEvent,
    AttachmentRemovedEvent,
    RunRemovedEvent,
    ExecutionRemovedEvent,
    ConsoleRemovedEvent,
    VariableRemovedEvent,
    ModelRemovedEvent,
    ResetEvent,
    ReadyEvent,
  ])
  .describe("Any event a notebook stream carries.");

export type NotebookStreamEvent = zod.input<typeof NotebookStreamEvent>;
export type NotebookStreamEventOutput = zod.output<typeof NotebookStreamEvent>;

export const ObjectKind = zod
  .enum([
    "host",
    "project",
    "notebook",
    "document",
    "cell",
    "runtime",
    "attachment",
    "run",
    "execution",
    "output",
    "console",
    "input",
    "variable",
    "analysis",
    "model",
    "marimo.breakpoints",
    "marimo.configuration",
    "custom",
  ])
  .describe(
    "The kinds a stream carries, and the values `kinds` accepts. The catalog stream carries host, project, notebook, runtime, and attachment. A notebook's stream carries notebook, document, cell, runtime, attachment, run, execution, output, console, input, variable, analysis, model, marimo.breakpoints, marimo.configuration, and custom. Custom events describe occurrences rather than object state.",
  );

export type ObjectKind = zod.input<typeof ObjectKind>;
export type ObjectKindOutput = zod.output<typeof ObjectKind>;

export const Process = zod
  .object({
    pid: zod.int().min(1).describe("The process id."),
    started_at: Timestamp.describe("When the process started."),
  })
  .describe(
    "The process that wrote a record. A client checks that a process\nwith this `pid` that started at `started_at` still exists. If it\ndoes not, the record is stale and may be removed.\n",
  );

export type Process = zod.input<typeof Process>;
export type ProcessOutput = zod.output<typeof Process>;

export const HostRecord = zod
  .object({
    version: zod
      .literal(1)
      .describe(
        "The version of this record's format. This document describes version 1.",
      ),
    process: Process,
    name: zod
      .string()
      .describe(
        "A label for the host to show people, such as `VS Code` or `marimo`. Two hosts can share a name; the filename is the identity.",
      ),
    url: zod
      .string()
      .describe(
        "Where the host's API is. The scheme is `http`, and the host part is `127.0.0.1` or `[::1]`, written exactly that way.",
      ),
    token: zod
      .string()
      .min(1)
      .describe("The secret a client sends to prove it read the record."),
  })
  .describe(
    "A host record is the file a host writes so that clients can find\nit. A host writes `<marimo-state-dir>/hosts-v1/<id>.json` once its API\nis serving at `url`, where `<id>` is an identifier the host makes\nup each time it starts. The record does not change while the host\nruns, and the host removes it when it stops.\n\nA client reads `version` before anything else and skips any record\nit cannot parse or whose version it does not support. It also\nchecks that the file and its directory belong to the current user\nand cannot be read by others, and that `url` points at this\nmachine.\n",
  );

export type HostRecord = zod.input<typeof HostRecord>;
export type HostRecordOutput = zod.output<typeof HostRecord>;

export const invalidRequestProblemStatusDefault = 400;
export const invalidRequestProblemTitleDefault = `Invalid request`;

export const InvalidRequestProblem = zod.object({
  detail: zod.string().optional(),
  instance: zod.string().optional(),
  type: zod.enum(["urn:marimo:problem:invalid-request"]),
  status: zod.literal(400).default(invalidRequestProblemStatusDefault),
  title: zod.string().default(invalidRequestProblemTitleDefault),
});

export type InvalidRequestProblem = zod.input<typeof InvalidRequestProblem>;
export type InvalidRequestProblemOutput = zod.output<
  typeof InvalidRequestProblem
>;

export const unauthorizedProblemStatusDefault = 401;
export const unauthorizedProblemTitleDefault = `Unauthorized`;

export const UnauthorizedProblem = zod.object({
  detail: zod.string().optional(),
  instance: zod.string().optional(),
  type: zod.enum(["urn:marimo:problem:unauthorized"]),
  status: zod.literal(401).default(unauthorizedProblemStatusDefault),
  title: zod.string().default(unauthorizedProblemTitleDefault),
});

export type UnauthorizedProblem = zod.input<typeof UnauthorizedProblem>;
export type UnauthorizedProblemOutput = zod.output<typeof UnauthorizedProblem>;

export const forbiddenProblemStatusDefault = 403;
export const forbiddenProblemTitleDefault = `Forbidden`;

export const ForbiddenProblem = zod.object({
  detail: zod.string().optional(),
  instance: zod.string().optional(),
  type: zod.enum(["urn:marimo:problem:forbidden"]),
  status: zod.literal(403).default(forbiddenProblemStatusDefault),
  title: zod.string().default(forbiddenProblemTitleDefault),
});

export type ForbiddenProblem = zod.input<typeof ForbiddenProblem>;
export type ForbiddenProblemOutput = zod.output<typeof ForbiddenProblem>;

export const notFoundProblemStatusDefault = 404;
export const notFoundProblemTitleDefault = `Not found`;

export const NotFoundProblem = zod.object({
  detail: zod.string().optional(),
  instance: zod.string().optional(),
  type: zod.enum(["urn:marimo:problem:not-found"]),
  status: zod.literal(404).default(notFoundProblemStatusDefault),
  title: zod.string().default(notFoundProblemTitleDefault),
});

export type NotFoundProblem = zod.input<typeof NotFoundProblem>;
export type NotFoundProblemOutput = zod.output<typeof NotFoundProblem>;

export const methodNotAllowedProblemStatusDefault = 405;
export const methodNotAllowedProblemTitleDefault = `Method not allowed`;

export const MethodNotAllowedProblem = zod.object({
  detail: zod.string().optional(),
  instance: zod.string().optional(),
  type: zod.enum(["urn:marimo:problem:method-not-allowed"]),
  status: zod.literal(405).default(methodNotAllowedProblemStatusDefault),
  title: zod.string().default(methodNotAllowedProblemTitleDefault),
});

export type MethodNotAllowedProblem = zod.input<typeof MethodNotAllowedProblem>;
export type MethodNotAllowedProblemOutput = zod.output<
  typeof MethodNotAllowedProblem
>;

export const conflictProblemStatusDefault = 409;
export const conflictProblemTitleDefault = `Conflict`;

export const ConflictProblem = zod.object({
  detail: zod.string().optional(),
  instance: zod.string().optional(),
  type: zod.enum(["urn:marimo:problem:conflict"]),
  status: zod.literal(409).default(conflictProblemStatusDefault),
  title: zod.string().default(conflictProblemTitleDefault),
});

export type ConflictProblem = zod.input<typeof ConflictProblem>;
export type ConflictProblemOutput = zod.output<typeof ConflictProblem>;

export const noRuntimeProblemStatusDefault = 409;
export const noRuntimeProblemTitleDefault = `No runtime`;

export const NoRuntimeProblem = zod.object({
  detail: zod.string().optional(),
  instance: zod.string().optional(),
  type: zod.enum(["urn:marimo:problem:no-runtime"]),
  status: zod.literal(409).default(noRuntimeProblemStatusDefault),
  title: zod.string().default(noRuntimeProblemTitleDefault),
});

export type NoRuntimeProblem = zod.input<typeof NoRuntimeProblem>;
export type NoRuntimeProblemOutput = zod.output<typeof NoRuntimeProblem>;

export const DecisionOption = zod
  .object({
    id: zod.string().describe("Identifies this answer."),
    label: zod.string().describe("Text to show a person."),
  })
  .describe("One possible answer to a decision.");

export type DecisionOption = zod.input<typeof DecisionOption>;
export type DecisionOptionOutput = zod.output<typeof DecisionOption>;

export const Decision = zod
  .object({
    id: zod
      .string()
      .describe("Identifies the question when the client answers it."),
    prompt: zod.string().describe("The question, worded for a person."),
    options: zod.array(DecisionOption).describe("The possible answers."),
  })
  .describe(
    "A question the host needs answered before it can carry out a\nrequest. The client answers by repeating the request with\n`decisions` in the body, mapping this `id` to the `id` of an\noption.\n",
  );

export type Decision = zod.input<typeof Decision>;
export type DecisionOutput = zod.output<typeof Decision>;

export const decisionRequiredProblemStatusDefault = 409;
export const decisionRequiredProblemTitleDefault = `Decision required`;

export const DecisionRequiredProblem = zod.object({
  detail: zod.string().optional(),
  instance: zod.string().optional(),
  decisions: zod
    .array(Decision)
    .describe(
      "The choices the client has to make before the host can carry out the request.",
    ),
  type: zod.enum(["urn:marimo:problem:decision-required"]),
  status: zod.literal(409).default(decisionRequiredProblemStatusDefault),
  title: zod.string().default(decisionRequiredProblemTitleDefault),
});

export type DecisionRequiredProblem = zod.input<typeof DecisionRequiredProblem>;
export type DecisionRequiredProblemOutput = zod.output<
  typeof DecisionRequiredProblem
>;

export const preconditionFailedProblemIndexMin = 0;

export const preconditionFailedProblemStatusDefault = 412;
export const preconditionFailedProblemTitleDefault = `Precondition failed`;

export const PreconditionFailedProblem = zod.object({
  detail: zod.string().optional(),
  instance: zod.string().optional(),
  index: zod
    .int()
    .min(preconditionFailedProblemIndexMin)
    .describe(
      "The position of the first stale entry in the request, counted in an edit's `changes` or a run's `cells`. `0` for a save with a stale `If-Match`.",
    ),
  cell: zod
    .union([Cell, zod.null()])
    .describe(
      "The cell that entry named, as it now is. Null when the document does not have it, or when the entry named the order or the whole document.",
    ),
  document: Document.describe("The document as it now is."),
  type: zod.enum(["urn:marimo:problem:precondition-failed"]),
  status: zod.literal(412).default(preconditionFailedProblemStatusDefault),
  title: zod.string().default(preconditionFailedProblemTitleDefault),
});

export type PreconditionFailedProblem = zod.input<
  typeof PreconditionFailedProblem
>;
export type PreconditionFailedProblemOutput = zod.output<
  typeof PreconditionFailedProblem
>;

export const internalProblemStatusDefault = 500;
export const internalProblemTitleDefault = `Internal error`;

export const InternalProblem = zod.object({
  detail: zod.string().optional(),
  instance: zod.string().optional(),
  type: zod.enum(["urn:marimo:problem:internal"]),
  status: zod.literal(500).default(internalProblemStatusDefault),
  title: zod.string().default(internalProblemTitleDefault),
});

export type InternalProblem = zod.input<typeof InternalProblem>;
export type InternalProblemOutput = zod.output<typeof InternalProblem>;

export const unsupportedOperationProblemStatusDefault = 501;
export const unsupportedOperationProblemTitleDefault = `Unsupported operation`;

export const UnsupportedOperationProblem = zod.object({
  detail: zod.string().optional(),
  instance: zod.string().optional(),
  type: zod.enum(["urn:marimo:problem:unsupported-operation"]),
  status: zod.literal(501).default(unsupportedOperationProblemStatusDefault),
  title: zod.string().default(unsupportedOperationProblemTitleDefault),
});

export type UnsupportedOperationProblem = zod.input<
  typeof UnsupportedOperationProblem
>;
export type UnsupportedOperationProblemOutput = zod.output<
  typeof UnsupportedOperationProblem
>;

export const Problem = zod
  .union([
    InvalidRequestProblem,
    UnauthorizedProblem,
    ForbiddenProblem,
    NotFoundProblem,
    MethodNotAllowedProblem,
    ConflictProblem,
    NoRuntimeProblem,
    DecisionRequiredProblem,
    PreconditionFailedProblem,
    InternalProblem,
    UnsupportedOperationProblem,
  ])
  .describe(
    "An error. Every error response is a problem, following RFC 9457, and is served as `application/problem+json`. `type` says which. A client ignores members it does not recognize. Hosts redact tokens from errors.",
  );

export type Problem = zod.input<typeof Problem>;
export type ProblemOutput = zod.output<typeof Problem>;

export const unknownProblemStatusMin = 400;
export const unknownProblemStatusMax = 599;

export const UnknownProblem = zod
  .looseObject({
    type: zod.string().describe("What kind of problem this is, as a URI."),
    title: zod
      .string()
      .describe("A short, human-readable name for the kind of problem."),
    status: zod
      .int()
      .min(unknownProblemStatusMin)
      .max(unknownProblemStatusMax)
      .describe("The HTTP status code of the response."),
    detail: zod
      .string()
      .optional()
      .describe("A human-readable explanation of what went wrong this time."),
  })
  .describe(
    "A problem of a type this version does not define. A host on a later version can send one, and a client falls back to its `status`.",
  );

export type UnknownProblem = zod.input<typeof UnknownProblem>;
export type UnknownProblemOutput = zod.output<typeof UnknownProblem>;

export const ConfigurationChange = zod.strictObject({
  path: zod.array(zod.string()),
  value: JsonValue.optional(),
  unset: zod.boolean().optional(),
});

export type ConfigurationChange = zod.input<typeof ConfigurationChange>;
export type ConfigurationChangeOutput = zod.output<typeof ConfigurationChange>;

export const SetConfigurationRequest = zod.strictObject({
  source_id: zod.string(),
  changes: zod.array(ConfigurationChange),
});

export type SetConfigurationRequest = zod.input<typeof SetConfigurationRequest>;
export type SetConfigurationRequestOutput = zod.output<
  typeof SetConfigurationRequest
>;

export const ReplaceBreakpointsRequest = zod.strictObject({
  cells: zod
    .record(CellId, zod.array(BreakpointLine))
    .describe("One-based breakpoint lines by cell id."),
});

export type ReplaceBreakpointsRequest = zod.input<
  typeof ReplaceBreakpointsRequest
>;
export type ReplaceBreakpointsRequestOutput = zod.output<
  typeof ReplaceBreakpointsRequest
>;

export const ModelAccepted = zod
  .object({
    id: ModelId,
    request_id: zod
      .string()
      .describe(
        "The request's `Idempotency-Key`, which the events it causes carry.",
      ),
  })
  .describe(
    "Acknowledges that the host accepted a request for a model. The outcome arrives on the notebook stream.",
  );

export type ModelAccepted = zod.input<typeof ModelAccepted>;
export type ModelAcceptedOutput = zod.output<typeof ModelAccepted>;

export const SendModelRequest = zod
  .strictObject({
    message: JsonValue.describe(
      "The message defined by the named contract. The host publishes the original message on acceptance.",
    ),
    buffers: zod
      .array(zod.string())
      .optional()
      .describe(
        "Binary data that accompanies the message, each base64-encoded.",
      ),
  })
  .describe("A message for a model.");

export type SendModelRequest = zod.input<typeof SendModelRequest>;
export type SendModelRequestOutput = zod.output<typeof SendModelRequest>;

export const UpdateModelRequest = zod
  .strictObject({
    state: zod
      .record(zod.string(), JsonValue)
      .describe(
        "The members to change. Each replaces the member of the same name; members left out are unchanged, and null is a value.",
      ),
  })
  .describe("A change to some members of a model's state.");

export type UpdateModelRequest = zod.input<typeof UpdateModelRequest>;
export type UpdateModelRequestOutput = zod.output<typeof UpdateModelRequest>;

export const EmitRequest = zod
  .strictObject({
    type: zod
      .string()
      .min(1)
      .describe(
        "A namespaced event type under a namespace the producer controls, such as `marimo.pair.agent-message`. Clients ignore types they do not recognize while retaining the stream cursor.",
      ),
    data: JsonValue.describe(
      "Any JSON value, including null. The producer defines its schema and consumers of the type validate it.",
    ),
  })
  .describe("A custom event to publish on the notebook stream.");

export type EmitRequest = zod.input<typeof EmitRequest>;
export type EmitRequestOutput = zod.output<typeof EmitRequest>;

export const UpdateNotebookRequest = zod
  .strictObject({
    path: zod
      .string()
      .optional()
      .describe(
        "The new location, relative to the project root and written the way the host's operating system writes paths.",
      ),
    name: zod.string().optional().describe("The new label to show people."),
  })
  .describe("The fields to change. At least one is present.");

export type UpdateNotebookRequest = zod.input<typeof UpdateNotebookRequest>;
export type UpdateNotebookRequestOutput = zod.output<
  typeof UpdateNotebookRequest
>;

export const CellVersion = zod
  .object({
    etag: Etag,
    code_fingerprint: CodeFingerprint,
    version: zod.int().min(1).describe("The cell's version after the edit."),
  })
  .describe("A cell's etag, code fingerprint, and version after an edit.");

export type CellVersion = zod.input<typeof CellVersion>;
export type CellVersionOutput = zod.output<typeof CellVersion>;

export const EditResponse = zod
  .object({
    document: Document,
    cells: zod
      .record(zod.string(), zod.union([CellVersion, zod.null()]))
      .describe(
        "The version of each cell the request created or changed, by id, and null for each cell it deleted.",
      ),
  })
  .describe(
    "The document as an edit or save left it, or at a later revision, and the cells it touched.",
  );

export type EditResponse = zod.input<typeof EditResponse>;
export type EditResponseOutput = zod.output<typeof EditResponse>;

export const SaveRequest = zod
  .strictObject({
    decisions: zod
      .record(zod.string(), zod.string())
      .optional()
      .describe(
        "Answers to the questions in a `decision-required` problem, as for `runtime.start`.",
      ),
  })
  .describe(
    "What a save needs from the client, which is nothing until the host asks a question. `{}` is the usual body.",
  );

export type SaveRequest = zod.input<typeof SaveRequest>;
export type SaveRequestOutput = zod.output<typeof SaveRequest>;

export const StartRuntimeRequest = zod.strictObject({
  decisions: zod
    .record(zod.string(), zod.string())
    .optional()
    .describe(
      "Answers to the questions in a `decision-required` problem.\nEach key is a decision's `id` and each value is the `id` of\nthe chosen option. A client that already knows its choices can\nsend them the first time.\n",
    ),
});

export type StartRuntimeRequest = zod.input<typeof StartRuntimeRequest>;
export type StartRuntimeRequestOutput = zod.output<typeof StartRuntimeRequest>;

export const ExecuteRequest = zod
  .strictObject({
    code: zod
      .string()
      .describe(
        "Python code that can read the notebook's current values.\nAssignments stay local to the call. Changes to shared objects persist.\n",
      ),
  })
  .describe("Python code to execute with access to notebook values.");

export type ExecuteRequest = zod.input<typeof ExecuteRequest>;
export type ExecuteRequestOutput = zod.output<typeof ExecuteRequest>;

export const RequestedCell = zod.strictObject({
  id: CellId,
  etag: Etag.optional().describe(
    "The cell's `etag` as last read. A cell whose source, name, or config differs is `precondition-failed`. Absent, the cell runs as it is.",
  ),
});

export type RequestedCell = zod.input<typeof RequestedCell>;
export type RequestedCellOutput = zod.output<typeof RequestedCell>;

export const RunRequest = zod
  .strictObject({
    cells: zod
      .array(RequestedCell)
      .min(1)
      .describe(
        "Cells to run by id. The notebook's execution settings determine their order and whether dependent cells run too.",
      ),
  })
  .describe("Notebook cells to run.");

export type RunRequest = zod.input<typeof RunRequest>;
export type RunRequestOutput = zod.output<typeof RunRequest>;

export const InputReplyRequest = zod
  .strictObject({
    value: zod
      .string()
      .describe(
        "The text to deliver to the input exactly as submitted, including an empty string when the answer is empty.",
      ),
  })
  .describe("The answer to one pending input.");

export type InputReplyRequest = zod.input<typeof InputReplyRequest>;
export type InputReplyRequestOutput = zod.output<typeof InputReplyRequest>;

export const OpenNotebookResponse = zod.object({
  url: zod
    .string()
    .describe(
      "The URL the host used to show the notebook, with the host's token omitted.",
    ),
});

export type OpenNotebookResponse = zod.input<typeof OpenNotebookResponse>;
export type OpenNotebookResponseOutput = zod.output<
  typeof OpenNotebookResponse
>;

export const cellConfigInputColumnDefault = null;
export const cellConfigInputDisabledDefault = false;
export const cellConfigInputHideCodeDefault = false;
export const cellConfigInputExpandOutputDefault = false;

export const CellConfigInput = zod
  .strictObject({
    column: zod
      .union([zod.int(), zod.null()])
      .default(cellConfigInputColumnDefault),
    disabled: zod.boolean().default(cellConfigInputDisabledDefault),
    hide_code: zod.boolean().default(cellConfigInputHideCodeDefault),
    expand_output: zod.boolean().default(cellConfigInputExpandOutputDefault),
  })
  .describe(
    "A cell's settings as a client writes them. A field left out takes its default.",
  );

export type CellConfigInput = zod.input<typeof CellConfigInput>;
export type CellConfigInputOutput = zod.output<typeof CellConfigInput>;

export const cellInputNameDefault = `_`;

export const CellInput = zod
  .strictObject({
    id: CellId.describe(
      "The cell's id. A client chooses the id of a cell it creates.",
    ),
    code: zod.string().describe("The cell's source code."),
    name: zod
      .string()
      .default(cellInputNameDefault)
      .describe("The cell's name. `_` for an anonymous cell."),
    config: CellConfigInput.optional(),
  })
  .describe(
    "A cell as a client writes it. Code must be a string, even when the host withholds source in cell records. Null is not an edit or a request to preserve existing source. The host derives the etags.",
  );

export type CellInput = zod.input<typeof CellInput>;
export type CellInputOutput = zod.output<typeof CellInput>;

export const CreateCell = zod
  .strictObject({
    kind: zod.enum(["create_cell"]),
    cell: CellInput,
  })
  .describe("Appends a new cell. An existing id is a failed precondition.");

export type CreateCell = zod.input<typeof CreateCell>;
export type CreateCellOutput = zod.output<typeof CreateCell>;

export const ReplaceCell = zod
  .strictObject({
    kind: zod.enum(["replace_cell"]),
    base_etag: zod.string().describe("The cell's etag as last read, or `*`."),
    cell: CellInput,
  })
  .describe(
    "Replaces an existing cell in place. A missing cell is a failed precondition.",
  );

export type ReplaceCell = zod.input<typeof ReplaceCell>;
export type ReplaceCellOutput = zod.output<typeof ReplaceCell>;

export const DeleteCell = zod
  .strictObject({
    kind: zod.enum(["delete_cell"]),
    id: CellId.describe("The cell to remove."),
    base_etag: zod.string().describe("The cell's etag as last read, or `*`."),
  })
  .describe("Removes a cell.");

export type DeleteCell = zod.input<typeof DeleteCell>;
export type DeleteCellOutput = zod.output<typeof DeleteCell>;

export const SetOrder = zod
  .strictObject({
    kind: zod.enum(["set_order"]),
    base_etag: zod
      .string()
      .describe("The document's `order_etag` as last read, or `*`."),
    order: zod
      .array(CellId)
      .describe(
        "Every cell id exactly once, in the new order, counting cells this edit creates and leaving out cells it deletes.",
      ),
  })
  .describe("Replaces the cell order.");

export type SetOrder = zod.input<typeof SetOrder>;
export type SetOrderOutput = zod.output<typeof SetOrder>;

export const Change = zod
  .union([CreateCell, ReplaceCell, DeleteCell, SetOrder])
  .describe("One change to the document, tagged on `kind`.");

export type Change = zod.input<typeof Change>;
export type ChangeOutput = zod.output<typeof Change>;

export const EditRequest = zod.strictObject({
  changes: zod
    .array(Change)
    .describe("The changes, applied in order as one unit."),
});

export type EditRequest = zod.input<typeof EditRequest>;
export type EditRequestOutput = zod.output<typeof EditRequest>;

export const CreateNotebookRequest = zod
  .strictObject({
    project_id: ProjectId,
    path: zod
      .string()
      .optional()
      .describe(
        "Where to put the file, relative to the project root and written the way the host's operating system writes paths.",
      ),
    name: zod
      .string()
      .optional()
      .describe(
        "A label to show people. In a project with a root it defaults to the filename.",
      ),
  })
  .describe(
    "The notebook's own fields, minus what the host assigns. A project with a root requires `path`; one without requires `name`.",
  );

export type CreateNotebookRequest = zod.input<typeof CreateNotebookRequest>;
export type CreateNotebookRequestOutput = zod.output<
  typeof CreateNotebookRequest
>;

/** The shared removal payload used by earlier clients. */
export const RemovedMessage = ProjectRemovedMessage.extend({
  id: zod.string(),
});
export type RemovedMessage = zod.input<typeof RemovedMessage>;
export type RemovedMessageOutput = zod.output<typeof RemovedMessage>;
