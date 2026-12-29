# @marimo-team/client

Connect to a marimo host to find notebooks, read their state, and request
edits or execution. A host serves notebooks through the
[host protocol](../../protocols/host/spec.md). `Client` works with the host's
catalog. `NotebookClient` works with one notebook.

## Connect to a host

Give `Client` the host's API base URL and token. These can come from your
application's configuration or the host's
[local discovery record](../../protocols/host/spec.md#local-discovery).

```ts
import { Client } from "@marimo-team/client";

const client = new Client("http://127.0.0.1:2718/api/marimo/v1", {
  token: "your-token",
});
```

Requests use HTTP and event streams use server-sent events. Pass `fetch`
alongside `token` to customize requests.

## Find notebooks

The catalog stream describes the host's notebooks, projects, runtimes, and
attachments. It also reports the host's capabilities. This example prints
the notebooks the host currently knows about.

```ts
for await (const event of client.events({ kinds: ["notebook"] })) {
  if (event.event === "notebook") {
    console.log(event.data.notebook.id, event.data.notebook.name);
  }
  if (event.event === "ready") break;
}
```

`ready` ends the initial snapshot. Breaking out closes the stream. Projects
may still be indexing when `ready` arrives, so more notebooks can appear
afterward.

## Discover local hosts in Node.js

`discoverHosts()` performs [local discovery](../../protocols/host/spec.md#local-discovery)
on macOS and Linux (requires `procps` on Linux). This example lists the notebooks
each discovered host currently knows about:

```ts
import { Client } from "@marimo-team/client";
import { discoverHosts } from "@marimo-team/client/node";

for await (const host of discoverHosts()) {
  const client = new Client(host.url, { token: host.token });
  for await (const event of client.events({ kinds: ["notebook"] })) {
    if (event.event === "ready") break;
    if (event.event === "notebook") {
      console.log(event.data.notebook.id, event.data.notebook.name);
    }
  }
}
```

## Work with a notebook

Use an id or a notebook record from the catalog to get a `NotebookClient`.
This example reads the document, prints its cell count, and asks the host
to save it. It assumes the notebook supports `notebook.save`.

```ts
import type { DocumentOutput } from "@marimo-team/client/protocol";

const notebook = client.notebook("n1");
let document: DocumentOutput | undefined;

for await (const event of notebook.events({ kinds: ["document"] })) {
  if (event.event === "document") document = event.data.document;
  if (event.event === "reset") document = undefined;
  if (event.event === "ready") break;
}

if (document === undefined) throw new Error("The host did not send a document");
console.log(`${document.order.length} cells`);

const result = await notebook.save({ ifMatch: document.etag });
if (result.ok) {
  console.log("Saved", result.data.document.etag);
} else {
  console.error(result.problem);
}
```

`ifMatch` makes the document's etag a precondition. If the document changes
before the save, the host returns a `precondition-failed` problem. Other actions, such
as `edit` and `run`, use the same result shape. The notebook's advertised
operations describe which actions it permits. Invalid request data,
invalid responses, and connection failures throw.

Marimo-specific operations are available under `notebook.extensions`. If the
notebook's `operations` list includes `notebook.extensions.breakpoints.replace`,
you can set its breakpoints even before starting a runtime. The set survives
runtime restarts and is available on the notebook stream as `marimo.breakpoints`.

Problems form a discriminated union. Checking `type` makes the fields for that
problem available without presence checks:

```ts
if (!result.ok && result.problem.type === "urn:marimo:problem:precondition-failed") {
  console.log("Current document", result.problem.document.etag);
  console.log("Stale entry", result.problem.index);
}
```

The client represents unrecognized problem types as `type: "unknown"`, retaining
the original type in `uri` and the common `status`, `title`, and optional `detail`
fields. Handle these by status. Known types with missing required fields or an
incorrect status are invalid responses and throw.

You can also construct a `NotebookClient` directly when you already know
the notebook's URL.

## Run cells or execute code

Run cells by id. The notebook's execution settings determine which dependent
cells run too.

```ts
await notebook.run({ cells: [{ id: "c1" }] });
```

Use `execute` to work with values already defined in the notebook. For example,
inspect a dataframe named `df`.

```ts
await notebook.execute({ code: "df.head()" });
```

Assignments in `execute` stay local to the call. Objects are shared with the
notebook, so changing a list or dataframe can affect it.

On marimo hosts, the internal `marimo._code_mode.get_context()` API provides
access to notebook cells and captured outputs, along with methods for editing
and running cells. The outputs are captured when execution begins.

Both methods return a `Run` in `result.data` on success, without waiting for
execution to finish. Runs wait their turn in a shared queue. Open the notebook
stream before submitting work to receive its progress and results.

## Interrupt or cancel work

`notebook.interrupt()` stops active runtime work, including work without a run
record, and ends queued runs as cancelled. It takes no runtime or run id.
An idle runtime accepts the request without affecting future work. An absent
or ended runtime returns `no-runtime`; a runtime that is `starting` or
`stopping` returns `conflict`.

`notebook.cancel({ runId })` cancels one queued or running run and leaves other
runs untouched. Cancelling a completed run returns a conflict problem.

Both keep the runtime alive. Their successful results contain a `Runtime` and
`Run`, respectively. These acknowledge the request; follow the notebook stream
to observe completion.

## Update a widget (experimental)

Use a `model` event from the notebook stream to update a widget. The host
must support `model.write`. For a slider with `steps=[1, 3, 6]`, send index
`1` to select `3` in Python.

```ts
import { Slider } from "@marimo-team/client/widgets";

if (event.event === "model" && event.data.model.contract === Slider.id) {
  const slider = notebook.model(event.data.model, Slider);
  const result = await slider.patch({ value: 1 });
  if (result.ok) console.log(result.data.state.value);
}
```

`slider.state` holds the original snapshot. Read the confirmed value from
the patch result.

## Synchronize an AnyWidget (experimental)

Each comm has one `anywidget.v1` record. A raw widget and its
`mo.ui.anywidget` wrapper share the same ID. Child comms have separate IDs.
The widget defines its own trait names. Use `writeModel` for a partial
trait update and `sendModelMessage` for a custom message.

For example, a drawing widget declares a binary `pixels` trait and handles
a `draw` message. Check that the notebook supports `model.write` and
`model.send` before using these operations.

```ts
import { AnyWidget } from "@marimo-team/client/widgets";

if (record.contract === AnyWidget.id) {
  const result = await notebook.writeModel(record.id, {
    state: {},
    buffers: ["AQID"],
    buffer_paths: [["pixels"]],
  });
  if (result.ok) {
    await notebook.sendModelMessage(record.id, {
      content: { action: "draw" },
    });
  }
}
```

Wait for write confirmation before sending a message that depends on the
new traits. A successful send acknowledges queue admission. Python can
reply through `model.posted`. Fresh snapshots contain confirmed traits
and omit past messages. See the [binary field rules](../../protocols/host/experimental/model/spec.md)
for how to replace a trait and its buffers.

## Call a widget function (experimental)

If the notebook supports `model.call`, use the functions that the widget
contract declares. Only the caller receives the result.

```ts
import { Table } from "@marimo-team/client/widgets";

if (event.event === "model" && event.data.model.contract === Table.id) {
  const table = notebook.model(event.data.model, Table);
  const args = { page_number: 0, page_size: 10, query: "apple" };
  const page = await table.rpcs.search(args);
  console.log(page.total_rows);

  const matches = await table.rpcs.get_row_ids({ search: args });
  if (matches.error) throw new Error(matches.error);
  console.log(matches.all_rows ? "All rows match" : matches.row_ids);
}
```

The client validates arguments before sending the call and checks the result
on return. Unknown fields in fixed argument records, including nested sort
keys, reject the promise. Omitted fields keep their Python defaults.
If the host rejects a call, the error includes the host problem as its `cause`.

Each table view keeps its own search. To share a row selection, call
`table.patch({ value: [rowId] })` with the row's ID in the original table.
For list and dictionary results, use `page.row_ids` when present. Otherwise,
use the page offset plus the row's position. Selectable dataframes include
`_marimo_row_id` in each row.

`get_row_ids` covers all pages. When every row matches, it returns
`all_rows: true` and an empty `row_ids` list to avoid sending every ID.
Check `all_rows` before using the list. Patching `value` with `[]` clears
the selection.

## Follow a live chat (experimental)

Bind `const chat = notebook.model(record, Chat)` and read
`chat.state.value.messages`. Subscribe before starting a turn with
`chat.rpcs.send_prompt({ request_id, messages, config })`. Supply a fresh
`request_id`, the full conversation including the new input, and the
generation settings. The call returns `null` when Python schedules the reply.
To stop generation, call `chat.rpcs.cancel_prompt({ request_id })`.

For each `model.posted` event with the matching model ID, parse
`event.data.message.content` with `Chat.messages.parse`. Group events by
`message_id`. A `start` carries the last input. Feed each `chunk.content`
to the AI SDK in order. Ignore chunks if you missed the start.

On `finish`, close the stream. Python saves text and rich Python objects.
For `status: "client"`, only the initiating view submits the assembled
transcript. Include the reply ID and the complete transcript within 30 seconds.
For a standalone chat, use the parsed event and the complete `ChatWireMessage[]`.

```ts
if (
  event.type === "finish" &&
  event.status === "client" &&
  event.message_id === request_id
) {
  await chat.patch({ value: { messages, reply_to: event.message_id } });
}
```

For a chat inside a form, update the form's draft.

Cancellation alone saves nothing. When you click Stop in the editor, the
initiating view waits for the matching `finish` with `status: "cancelled"`
before it saves the partial reply. Other views discard cancelled or
failed drafts. All views use the saved transcript on `model.patched`.

After a reconnect, read the new snapshot. It contains the saved messages
without the stream chunks.
If the sender disconnects before it submits a structured reply, the next
turn starts from the last saved transcript.

## Follow changes

Keep iterating after `ready` to follow changes. Streams reconnect and resume
from their last cursor. If they cannot resume, they deliver `reset` followed
by a new snapshot. Discard accumulated state on `reset` before applying the
snapshot.

To maintain a notebook list or document state from events, see the
[reducer guide](REDUCERS.md).

To follow events over a WebSocket or another connection, see the
[custom transport guide](TRANSPORTS.md).

## Contributing

See [CONTRIBUTING.md](../../CONTRIBUTING.md#setup) for repository setup.
Run package commands from the repository root:

```sh
pnpm --dir packages/client build
pnpm --dir packages/client typecheck
pnpm --dir packages/client test --run
```

Package imports resolve to `dist`; use `build --watch` while developing.
Omit `--run` to watch tests.

Protocol definitions live in [`packages/host-protocol`](../host-protocol/README.md).
Follow the [contract workflow](../../protocols/host/README.md#change-a-contract)
to regenerate OpenAPI and both language bindings. This client consumes
generated TypeScript and Zod schemas without an Effect runtime dependency.

### Generate widget contracts

Define the [contract in Python](../../marimo/_plugins/ui/_contracts) and add it
to [`CONTRACTS`](../../scripts/generate_widget_contracts.py). Pydantic generates
JSON Schema for config, state, optional live messages, RPC arguments and results. Orval generates one
[Zod module](src/widgets) per widget, such as `@marimo-team/client/widgets/slider`.
The widget runtime does not require Pydantic.

Write the documentation in the Python contract. Use `summary` for a short
description of a widget or RPC and `description` for details such as which
views share a change and how a call can fail. Use a class docstring for each
schema. For a functional `TypedDict` with hyphenated keys, set `__doc__`
after the declaration.

Document each field. Include units, defaults and the meaning of omitted or
null values where relevant. Use `Annotated` with `Description` from the
[contract module](../../marimo/_plugins/ui/_contracts/model.py).

```python
page_number: Annotated[int, Description("Zero-based page number.")]
```

The generator includes the documentation in the JSON contract and TypeScript
JSDoc. Schema and field descriptions also appear in Zod metadata. After you
build the client, hover over `table.rpcs.search` or `page_number` in your editor
to check the [table example](../../marimo/_plugins/ui/_contracts/table.py).

```sh
uv run python -m scripts.generate_widget_contracts
pnpm --dir packages/client codegen:widgets
pnpm --dir packages/client codegen:widgets:check
```

### Install from a pinned GitHub revision

```sh
pnpm add 'github:marimo-team/marimo#<commit>&path:/packages/client'
```

The `prepare` script builds the checked-in sources. pnpm may require allowing
that revision's build in `allowBuilds`.
