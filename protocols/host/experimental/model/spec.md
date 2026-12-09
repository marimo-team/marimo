# Models

A **model** is the state of one widget. It exists whether or not a client is
showing it, so a client without a view can read a slider's value and change it.
The output of an execution refers to a model by id, and a client places a view
there.

A model names a **contract**, such as `marimo.ui.slider.v1`, that defines its
`config`, its `state`, and the functions it offers. Clients MUST keep a model whose contract
they do not recognize and MUST NOT write to it.

The [UI model catalog](contracts/ui.v1.json) defines the wire state for
each public `mo.ui` export. Look up an export at `#/$defs/<export>` and
follow its reference. On a canonical entry, `x-rpc` maps registered function
names to the schemas for the call's `args` and the result's `value`.
References into [the plugin schemas](../../../../frontend/plugins.openapi.yaml)
use the same input and output definitions as the frontend. Schema generation
runs with `pnpm --filter @marimo-team/frontend plugins:generate-schema`.
The catalog describes payloads independently of runtime transport support.

The deprecated `experimental_data_editor` uses the `data_editor` contract.
`run_button` and `button` share a click counter. `batch` and `dictionary`
share a map of child wire values, and `array` uses a map with stringified
indices. These maps can contain partial child updates. A form starts with
null and submits its child's wire value. Cloned children retain their
existing ownership and function namespaces. Password text starts masked
when initialized with a secret. Its subsequent input is a string.

`anywidget` points to the existing comm model described below. Panel starts
with an empty state value and exchanges Bokeh patches through
`send_to_widget` and its existing comm messages.

The [slider contract](contracts/slider.v1.json) defines the fields for
`marimo.ui.slider.v1`. A slider with explicit steps uses the index of the
selected step as its wire value.

The [table contract](contracts/table.v1.json) carries the same selection as the
table view: a list of row IDs or a list of cell coordinates. For positional
tables, a position refers to the kernel's most recent search result. Two views
with different searches can therefore interpret the same position differently.
The model preserves the table's initial selection as supplied.

## Identity and lifetime

The runtime assigns a model's id when it constructs the model. An id names one
model: a later model MUST NOT receive the id of an earlier one, including after
a runtime restart. Ids are opaque, and clients MUST NOT parse them.

Hosts retain one record per model and publish it on the notebook stream before
the execution result that refers to it. A model is removed with the execution
that last reported it, so a cell that runs again or is deleted removes its
models. When the runtime stops, hosts MUST remove every model before
`runtime.removed`. Retained execution results may still refer to a removed
model; a view without a record accepts no input.

Clients learn that a model ended only from `model.removed`.

## Observing accepted requests

A subscription with `kinds=model` includes the record, its removal, and all
four model occurrences. Only current records appear in a snapshot.

For every accepted update or send, the host MUST publish one
`model.update.requested` or `model.send.requested` before any resulting
record, outcome, or reply. The occurrence carries the model ID under
`request.id`, the idempotency key under `request_id`, and the publication
time under `time`. A rejected HTTP request produces no occurrence. An
idempotent retry returns the stored response without publishing or executing
again. Live delivery and replay of a requested occurrence are observational.

The host MUST publish the submitted `state` object in
`model.update.requested`. For `model.send.requested`, the host MUST publish
the submitted `message` and any supplied `buffers`. For example, a
`marimo.rpc.v1` call includes the function name and complete `args` object.
These events preserve empty, nested, and unrecognized fields, including
values the kernel later rejects. Live subscribers and replay readers receive
the same request payload.

## Changing state

`model.update` asks the runtime to replace some members of a model's state. The
response acknowledges the request. The record keeps its state until the runtime
reports the outcome in a `model.update` event:

- `applied` carries the members as requested, also when nothing changed.
- `failed` carries the members as the runtime still holds them. Nothing
  changed.

Hosts MUST publish exactly one `model.update` event per accepted request, to
every attachment including the sender, with the request's key. Hosts MUST NOT
merge accepted requests. A change made by the runtime's own code produces the
same event without a `request_id`.

An update replaces each top-level member it names. Members it omits are
unchanged, null is a value, and a member cannot be deleted.

When an applied update changes state, the host publishes the full `model`
record before the outcome. Both events carry the same request key when the
change has one. A client can follow the current state through `model` and
`model.removed` alone. A failed or unchanged write produces the outcome
immediately after the requested occurrence.

## Messages

`model.send` delivers a message to a model. HTTP 202 acknowledges acceptance.
The requested occurrence precedes any reply. Receiving that occurrence
never starts a call, changes another view's search, or invokes an anywidget
`msg:custom` handler.
Messages the runtime sends arrive as `model.message` events. They are replayed
while event history is retained and never appear in a snapshot.

A message names its own contract, which defines whether it has a reply and
which reply ends an exchange. Replaying a message MUST NOT run anything again.

A client can call any function registered on a live model through the
[function call contract](contracts/rpc.v1.json), `marimo.rpc.v1`. The client
supplies the function name and its arguments. The kernel looks up that name
in the target model's function registry. Each function keeps its existing
argument schema, result format, and effects.

For example, a table's `search` takes `page_number`, `page_size`, and an
optional `query`. It returns a page and updates the table's current search
result. A later `get_size_bytes` call with `args: {}` estimates the size of
that result. Both calls preserve the selected source row IDs.

A client subscribes to model events before sending the call. Each observer
gets one terminal `result` or `error` message with the
model ID and the request's idempotency key. A call can finish before the HTTP
response reaches the client. An unknown function gives `not-found`, invalid
function arguments give `invalid-args`, and an execution failure gives
`failed`. Model removal settles pending calls with `removed`. After 30 seconds
a pending call gets `timeout` and the kernel can still finish its work. A
stream reset leaves the caller's outcome unknown.

The [custom message contract](contracts/custom.v1.json) carries an opaque
`content` value. Optional base64 buffers travel beside the payload. Custom
sends have no terminal reply or timeout. Anywidgets use this contract for
custom messages, and chat uses it for response chunks.

The [Effect module](../../../../packages/host-protocol/src/experimental/features/model.ts) defines the message formats and operations.
The [examples](fixtures/) show complete messages.

## Comm models

In edit mode, the [anywidget contract](contracts/anywidget.v1.json) names one
model per widget comm. A plain ipywidget can have a record without a code
reference. An anywidget with renderer code carries its URL and hash in
`config.esm`. Hot reload replaces this reference. An output of
`mo.ui.anywidget` refers to the comm model. Closing the comm ends the model.

Synchronized traits are top-level state fields. The kernel owns `_css` and
`_esm`. The state reserves `buffers` for base64 strings and `buffer_paths`
for their locations within the traits, in the same order. A partial write
supplies the paths and buffers for the traits it changes. The resulting record
includes the buffers of the other traits.

## Chat

The [chat contract](contracts/chat.v1.json) stores the conversation under
`state.value.messages`. A streamed chunk carries its prompt's `message_id`.
The registered functions are `get_chat_history({})`, `delete_chat_history({})`,
`delete_chat_message({index})`, `send_prompt({messages, config, request_id})`,
and `cancel_prompt({request_id})`. A headless RPC call to `send_prompt`
has the standard RPC timeout. The editor uses its existing transport for
`send_prompt` and `cancel_prompt` because generation can exceed that timeout.
