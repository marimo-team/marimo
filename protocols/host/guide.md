# The marimo host protocol

> [!WARNING]
> This guide is primarily for marimo developers. The host protocol is not yet
> stable. If you build a host or client against it, future marimo releases may
> require changes to your implementation.

The marimo host protocol is a contract between a program that manages reactive
notebooks (the host) and one or more programs that work with them (clients).
It defines the requests, responses, and events they exchange.

A **host** is the server program that owns a notebook's shared state. It
decides which requests to accept and publishes changes to that state.

A **client** is a program that connects to the host to read notebook state,
request operations, and follow changes. A client can work with any host that
offers the operations it needs.

This guide introduces the notebook model and the tools for building clients and
hosts. See the [specification](spec.md) for protocol requirements or the
[glossary](#glossary) for terminology.

## Working with the host

The protocol uses a [client-server model][client-server] in which the host is
the source of truth for a notebook's shared state. It publishes immutable
**records** on an **event stream**. Each record describes one
[notebook object](#the-notebook-model) at a point in time. Clients subscribe
to the stream to follow changes and request **operations** over HTTP.

### Event stream and operations

When a client opens the [example notebook stream](fixtures/notebook-events.sse),
it receives records for three cells. Here is the `cell` event for `c3`,
showing just its ID and code.

```text
event: cell
data: {"cell":{"id":"c3","code":"x = 21"}}
```

The client stores the record as its local copy of the cell.

<img width="520" alt="A client opens the notebook stream and receives the current cell record from the host." src="https://github.com/user-attachments/assets/f41973f4-d4c0-4527-9fdd-90acc11411f4">

Whenever the cell changes, the host sends the complete record again with the
same ID, and the client replaces its local copy. It follows the same rule
whether it requested the change, another client did, or the change originated
on the host.

<img width="520" alt="The host sends a replacement cell record with the same ID, and the client updates its copy." src="https://github.com/user-attachments/assets/8546a55e-f833-4421-9deb-e952d02de894">

The `notebook` record on the same stream lists the [operations this client
may request](spec.md#capabilities) for the notebook.

```jsonc
{
  "event": "notebook",
  "data": {
    "notebook": {
      // Other notebook fields omitted.
      "operations": [
        "notebook.update",
        "notebook.edit"
        // Other permitted operations omitted.
      ]
    }
  }
}
```

Because the list includes `notebook.edit`, the client can ask the host to
change `c3` to `x = 22`. The [example request](fixtures/edit.json) batches
several changes. Its `replace_cell` change includes the
[etag](spec.md#editing-and-saving) of the cell the client read.

If the host accepts the edit, its [response](fixtures/edit-response.json)
includes the updated document and version information for the edited cell.
The host publishes the [replacement cell record](fixtures/edits.sse) to every
client following that cell, including the one that requested the edit.

<img width="520" alt="One client requests a cell edit. The host applies it and sends the same replacement cell record to both subscribed clients." src="https://github.com/user-attachments/assets/10df7884-117c-4c46-9403-695e9ce09491">

Notice how the requester learns from the response whether the host accepted
the edit and follows the change on the same stream as the other clients.

If another client submits an edit with the old etag, the host rejects that
edit. Its [response](fixtures/problems/precondition-failed.json) includes the
current cell, `x = 22`, so the client can revise its request.

<img width="520" alt="The host rejects an edit and replies to the requester. Both clients keep their current cell record." src="https://github.com/user-attachments/assets/ea4d6e4c-8c65-4838-b937-f742a03781c6">

### Opening the event stream

A client subscribes with `GET /notebooks/{notebook_id}/events`. For each
object matching the subscription, the host sends an event with its current
record. Together, these records form a **snapshot** of the notebook at one
point in time. The `ready` event marks the end of the snapshot. The stream
stays open for changes. [Example notebook stream](fixtures/notebook-events.sse)

<img width="520" alt="A client receives the initial records, sees ready, and continues to receive changes on the same stream." src="https://github.com/user-attachments/assets/8a485418-f2f1-4c46-b0a4-bd55e65a6768">

A **cursor** is an event ID that marks a position in the stream. In this
abbreviated stream filtered to cells (`kinds=cell`), `ready` gives the client
its first cursor, `95`. The next event updates the same cell at cursor `96`.

```text
event: cell
data: {"cell":{"id":"c3","code":"x = 21"}}

id: 95
event: ready
data: {}

id: 96
event: cell
data: {"cell":{"id":"c3","code":"x = 22"}}
```

If the client disconnects here, it reopens the same stream with the same
filter and sends its last cursor in the `Last-Event-ID` header.

```http
GET /notebooks/n1/events?kinds=cell
Last-Event-ID: 96
```

The host sends changes since that cursor. If it cannot resume, it sends
`reset`, and the client discards its cursor and local records before
reading a fresh snapshot.
[Filtering and resuming a stream](spec.md#following-state)

## The notebook model

The host protocol gives hosts and clients a shared model of a reactive
program. In that model, a **notebook** links the source in each cell to
its executions and their results. If one cell defines `x` and another
reads it, a client can tell whether the second cell's result is
[still current](spec.md#variables-and-result-freshness) after `x` changes.

The notebook's [document](spec.md#documents-and-cells) holds its editable
source, organized into cells. At most one [runtime](spec.md#runtimes-and-attachments)
is attached at a time to evaluate code. When it stops, the notebook keeps its
identity, document, and any results the host retains.

```text
notebook
|-- document
|   `-- cells in document order
|-- runtime (at most one)
|-- attachments (one per open notebook stream)
`-- runs
    `-- executions (cell or scratch code)
        `-- output, console entries, input prompts, bound variables
```

A **run** groups one cycle of reactive work. A client can request a run to
evaluate a cell, or the runtime can schedule one in response to a user action
(such as moving a slider). If evaluating one cell triggers a dependent cell,
each evaluation has its own **execution** in the same run.

Each cell execution identifies its cell and owns the output and console entries
it produced. A [restored result](fixtures/execution-restored.json) can still
identify its cell when the original run is unknown.

## Implementations

The same client can work with hosts that store notebooks or run code
differently. Current development focuses on the Python server and web client
included in the `marimo` CLI.

### Hosts

- The **`marimo` CLI** includes the [reference host implementation](../../marimo/_server/host/),
  a Python server that uses a [Starlette ASGI router](../../marimo/_server/host/api.py)
  for operations and event streams. `marimo edit` exposes the host API to local
  clients, and `marimo run` gives each app session a private notebook.
  [Mounted ASGI apps](../../docs/guides/deploying/programmatically.md) also use
  a private notebook per session.
- [**marimohub**](https://marimohub.docs.marimo.io/host-protocol) is a remote host
  that implements a subset of the protocol. It lists, creates, and renames
  notebooks without starting Python. For cell edits and execution, it starts or
  reuses an editor sandbox and acts as a client of the marimo server running there.

### Clients

- The [**marimo web client**](../../frontend/) provides the editor in `marimo edit`
  and the app view in `marimo run`. It uses the host protocol for notebook state
  and execution, and other internal server APIs for features such as [file browsing](../../marimo/_server/api/endpoints/file_explorer.py).
- [Pair](../../docs/guides/generate_with_ai/marimo_pair.md) uses the host
  catalog to find running notebooks with `marimo pair list`. Its standalone
  CLI and Model Context Protocol (MCP) server for agents are in development.

The [moku](https://github.com/marimo-team/moku) playground has a notebook
editor and a cell dependency viewer built entirely on the host protocol.

## Building on the protocol

marimo uses Effect's [`HttpApi`](https://effect.website/docs/v4/api/effect/http-api/HttpApi)
to define the host API independently of its implementation. The contract,
[`Host.Api`](../../packages/host-protocol/README.md), declares each endpoint's
request, responses, errors, and stream events.

In Effect, [`HttpApiClient`](../../packages/host-protocol/README.md#connect-with-effect)
builds a typed client directly from `Host.Api`.
[`HttpApiBuilder`](../../packages/host-protocol/README.md#implement-a-host)
uses the same contract to type-check the handlers you write for a host.
The [`@marimo-team/client`](../../packages/client/README.md) package provides
a TypeScript client that resumes event streams after a disconnect.

### The contract in OpenAPI

The TypeScript contract can be exported as an OpenAPI document to generate
clients and server interfaces in other languages.

```ts
import { Host } from "@marimo-team/host-protocol";
import { OpenApi } from "effect/http-api";

const document = OpenApi.fromApi(Host.Api, {
  referencePolicy: Host.referencePolicy,
});
console.log(JSON.stringify(document, null, 2));
```

The repository also provides a [command to print the OpenAPI document](README.md#get-the-openapi-document).

### The contract in Effect

You can also inspect the original declaration with
[`HttpApi.reflect`](https://effect.website/docs/v4/api/effect/http-api/HttpApi#category-reflection).
Reflection lets a generator choose how Effect's endpoint groups, handler names,
and schemas map to types and methods in another language.

```ts
import { Host } from "@marimo-team/host-protocol";
import { HttpApi } from "effect/http-api";

HttpApi.reflect(Host.Api, {
  onGroup({ group }) {
    console.log(group.identifier);
  },
  onEndpoint({ endpoint }) {
    console.log(`  ${endpoint.identifier}: ${endpoint.method} ${endpoint.path}`);
  },
});
```

marimo's [Python generator](../../packages/host-protocol/scripts/python.ts)
uses the OpenAPI schemas to generate models and event types. It reads the
groups and endpoints with `HttpApi.reflect` to generate call and result types
for each operation and the [handler
interfaces](../../marimo/_core/protocol/api.py) that the Python host
implements.

## Developing host features in marimo

The host protocol focuses on reactive notebooks. Most work here brings
existing marimo features to the host API.

- An [experimental protocol feature](#adding-an-experimental-protocol-feature)
  is a proposed addition to the public API for independent hosts and clients.
- A [host API extension](#defining-a-host-api-extension) is internal to the
  [marimo web client](../../frontend/) and [Python server](../../marimo/_server/).
  Start here for new web client features unless independent clients need them too.

### Adding an experimental protocol feature

Standardizing a feature requires a request for comments (RFC) and commits
marimo to maintaining the API. Discuss the use case with the marimo team
before drafting the RFC. Explain why independent clients need the behavior
and how it fits the notebook model.

marimo can ship [experimental features](experimental/README.md#add-a-feature)
such as [`notebook.emit`](experimental/emit/spec.md), which lets a client
publish a custom event on a notebook stream. The default [OpenAPI export](README.md#get-the-openapi-document)
omits these features. Pass `--experimental` to include them.

```ts
// packages/host-protocol/src/experimental/features/emit.ts
const Emit = HttpApiEndpoint.post("emit", "/notebooks/:notebook_id/emit", {
  params: P.notebook,
  headers: P.idempotent,
  payload: EmitRequest,
  success: [Schema.Void.pipe(HttpApiSchema.status(204))],
  error: [...Problems.Mutation.members],
}).annotate(OpenApi.Identifier, "notebook.emit");

export default defineFeature({ notebook: { endpoints: [Emit] } });
```

[Full endpoint definition](../../packages/host-protocol/src/experimental/features/emit.ts)
and [conformance tests](experimental/emit/conformance/test_emit.py).

### Defining a host API extension

The `marimo` CLI ships the server and web client together, so their extension
APIs can change between releases. In `marimo edit`, [`marimo.breakpoints`](../../packages/host-protocol/src/marimo/breakpoints.ts)
lets the web client replace a notebook's debugger breakpoints. The
[server](../../marimo/_server/extensions/breakpoints/extension.py) publishes
the updated set on the notebook stream.

```ts
// packages/host-protocol/src/marimo/breakpoints.ts
export default defineHostExtension({
  name: "marimo.breakpoints",
  record: Breakpoints,
  endpoints: [Replace],
});
```

For either design, identify the [notebook objects](#the-notebook-model),
their lifetimes, and the operations a client can request.

## Glossary

The [**marimo host protocol**](spec.md) defines how hosts and clients exchange
requests, responses, and events when working with reactive notebooks.

### Hosts and clients

- A **host** is the server that owns a notebook's shared state. The
  [marimo server](../../marimo/_server/host/) is the reference host.
- The [**host API**](spec.md#connecting-to-the-host-api) consists of the
  HTTP endpoints and event streams a host exposes to clients.
- A **client** is a program that uses the host API to read state or request
  operations.
- The [**marimo web client**](../../frontend/) provides the notebook editor
  in `marimo edit` and the app view in `marimo run`.

### Finding a notebook

- Through [**local discovery**](spec.md#local-discovery), a client finds a host
  on the same machine. The host publishes a [**host record**](fixtures/record.json),
  a file containing its API address and access token.
- The [**catalog stream**](fixtures/events.sse) tells clients which projects
  and notebooks a host serves and how that catalog changes.
- A [**project**](spec.md#projects-and-identity) groups notebooks on a host.
  On a file-based host, a project can correspond to a directory.

### Notebooks and execution

- A **notebook** is a document together with its retained execution results.
  It keeps its identity when its runtime restarts.
- The [**document**](spec.md#documents-and-cells) is the notebook's editable
  source. It orders the [**cells**](fixtures/cell.json), each of which has its
  own code and settings.
- A **runtime** is the kernel that evaluates code for a notebook. A notebook
  can have at most one runtime at a time.
- A [**run**](spec.md#runs-and-results) groups one cycle of reactive work.
  An **execution** records one attempt to evaluate a cell or scratch code.
  A run that evaluates three cells has a separate execution for each.
- An execution's **output** is its displayed result. Its **console** contains
  the text and media it wrote, in order.

### Operations and permissions

- An **operation** is a named action a client can request, such as `notebook.edit`.
- The host's [**capabilities**](spec.md#capabilities) list the operations it
  supports. A project or notebook lists the operations this client may request there.
- An [**etag**](spec.md#editing-and-saving) identifies the contents of a
  document or cell. The host rejects a request to replace a cell if its etag
  has changed since the client read it.

### Following notebook state

- A [**notebook stream**](fixtures/notebook-events.sse) carries events for one
  notebook. An [**attachment**](spec.md#runtimes-and-attachments) represents
  one open connection to that stream. Two tabs following the same notebook
  have separate attachments.
- A **record** is an immutable description of one object at a point in time.
  When a cell changes, the host publishes a replacement record with the same cell ID.
- An **event** is a message on the stream. A `cell` event carries a cell record.
- A [**snapshot**](spec.md#following-state) contains the current records matching
  a subscription. The host sends each record in its own event, then sends `ready`.
- A **cursor** is an event ID marking a position in the stream. To resume a
  subscription, the client sends its last cursor in `Last-Event-ID`.
  [Reconnect example](#opening-the-event-stream)
- A [**notebook replica**](../../frontend/src/core/notebook/replica/replica.ts)
  is a client's local copy of the notebook state confirmed by the host.

### Features and extensions

- An [**experimental protocol feature**](experimental/README.md) is a candidate
  for the shared contract, such as [document analysis](experimental/analysis/spec.md).
- A [**host API extension**](../../packages/host-protocol/README.md#where-does-a-feature-belong)
  adds records or operations specific to a host. marimo currently defines
  extensions only for applications that use its web client and Python server together.

[client-server]: https://en.wikipedia.org/wiki/Client%E2%80%93server_model
