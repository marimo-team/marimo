# Widget models

A **model** holds the configuration and state of one widget. Several outputs
can display the same widget. All views share its state.

Each [model](fixtures/model.json) has an opaque `id` and a versioned
`contract`. The contract defines the fields in `config` and `state`.
The ID MUST be a nonempty URL path segment. It MUST NOT contain a slash
or equal `.` or `..`. Clients percent-encode the segment when building URLs.
Clients that do not recognize the contract MUST NOT write to the model.

## Lifetime

A current result or a notebook binding keeps a model available, even if
the cell that created the binding is stale. A stale display or a private
cache alone cannot keep it available. If a rerun reuses the same widget,
its model stays available throughout the rerun.

The runtime withdraws a model after its last use. Closing the widget's
comm withdraws the model even if a binding remains. Removing an execution
alone does not withdraw the model. The host MUST publish `model.removed`
when the runtime withdraws a model or exits.
An output can outlive its model, but its views can no longer accept input.

## Events

Subscribe to the [notebook stream](fixtures/notebook-events.sse) with
`kinds=model`. Model events belong to the notebook. A stream filtered by
`run_id` excludes them.

| Event | What the client does |
| --- | --- |
| `model` | Store `data.model`, replacing any record with the same ID. |
| `model.patched` | Replace the fields at `data.patch.id` named by `data.patch.state` and `data.patch.buffer_paths`. |
| `model.posted` | Deliver `data.message.content` and any `data.message.buffers` to views of `data.message.id`. |
| `model.removed` | Discard the model at `data.id`. |

A patch replaces each top-level field it names, including an entire nested
object. Omitted fields keep their values. An explicit `null` sets a field
to `null`.

The host MUST publish a model before the first output that uses it.
A resumed stream replays retained events in order. A fresh snapshot,
including one after a reset, MUST include each live model once, before
its outputs. Snapshot records omit the cursor and timestamp. Snapshots
MUST omit patches and messages.

## Binary fields

Records, patches, write requests and write replies can carry `buffers`
and `buffer_paths` alongside `state`. Each path identifies where to insert
the Base64-decoded bytes at the same index in `buffers`.

```json
{
  "state": {"buffers": "preview", "layers": [null]},
  "buffers": ["AQID", "BAUG"],
  "buffer_paths": [["pixels"], ["layers", 0]]
}
```

Here `pixels` and the first entry of `layers` are binary. The field
`state.buffers` is an ordinary string.

The two arrays MUST have the same length. Omitted arrays count as empty.
Each path MUST be unique and start with a string field name. Strings
select object keys and nonnegative integers select existing array entries.
The parent MUST exist in the supplied state. Omit a binary key from its
object and use a `null` placeholder in an array.

The first component of each path also names a field to replace, even
when `state` is empty. Discard all previous buffers for every replaced
field. Preserve buffers for other fields. A change to bytes alone counts
as a field change.

## Operations

Paths are relative to `/notebooks/{notebook_id}/models/{model_id}`.
Use the operations that both the host and notebook
[advertise](../../spec.md#capabilities). An unknown model returns `404`.
If the runtime exits or withdraws the model during a write or call, the
host returns `409`.

Include an `Idempotency-Key` with each request. Within the [retry
window](../../spec.md#requests-and-decisions), repeating the same request
with the same key waits for the original operation or returns its saved
response. Errors do not reserve the key.

### Write state

`model.write` uses `PATCH` on the model itself. The runtime accepts or
rejects all [requested fields](fixtures/write-request.json) together.
An invalid value returns `400`. On success, the host returns `200` with
the [confirmed values](fixtures/write-response.json) of all requested fields.

The host MUST publish only changed fields in `model.patched`. The reply
sets `patched` to `true` if the host published a patch for this write.
If nothing changed, the host returns `patched: false` and sends no patch.
A rejection before mutation produces no patch. If a widget callback raises
after mutating traits, the host reports the failure and publishes the
actual changes as an independent runtime update. If the runtime can no
longer read the widget's state, it withdraws the model.

The host assigns each new model a `version` of 1. Each replacement or
patch advances that model's version by one. A snapshot preserves the
current version. Messages and no-op writes do not advance it. JSON numbers
compare by value (including 1 and 1.0), separately from booleans.

A successful reply includes the version at confirmation, even on a no-op.
The stream can reach that version before or after the reply. Clients with
optimistic edits should keep them until the displayed model reaches that
version or later. Use the latest state from the stream to avoid undoing
later changes. Discard pending edits on removal or a fresh snapshot.
Versions are comparable only within one model lifetime.

The patch can arrive before the reply. The patch and any run the write
triggers carry the key in `data.request_id`. The reply does not wait for
dependent cells. A later failure leaves the confirmed state in place.

### Call a function

`model.call` uses `POST /calls/{function}`. The body contains the registered
function's [named arguments](fixtures/call-request.json), or `{}` for a
function without arguments. An unknown function returns `404`. Invalid
arguments return `400`.

The host returns `200` with the [result](fixtures/call-response.json)
directly in the body. The result can be any JSON value, including `null`.
The host MUST NOT include arguments, results, or errors in the notebook
stream or its snapshots.

### Send a message

`model.send` uses `POST /messages`. The [message](fixtures/send-request.json)
contains a JSON value in `content` and optionally an ordered array of
Base64 strings in `buffers`.

The host MUST return `202` with an empty body only after the runtime queue
accepts the message. If the queue cannot accept it, the host returns `409`.

The host MUST NOT echo client messages. When the runtime sends a message
for a live model, all model subscribers receive `model.posted`. The message
leaves the model's state unchanged.

The [Effect module](../../../../packages/host-protocol/src/experimental/features/model.ts)
defines the records, events, and operations.
