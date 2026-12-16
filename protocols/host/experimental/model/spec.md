# Widget models

A **model** holds the configuration and state of one widget. Several outputs
can display the same widget. All views share its state.

Each [model](fixtures/model.json) has an opaque `id` and a versioned
`contract`. The contract defines the fields in `config` and `state`.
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
| `model.patched` | Update the model at `data.patch.id` with `data.patch.state`. |
| `model.removed` | Discard the model at `data.id`. |

A patch replaces each top-level field it names, including an entire nested
object. Omitted fields keep their values. An explicit `null` sets a field
to `null`.

The host MUST publish only changed fields in `model.patched`.
The host MUST publish a model before the first output that uses it.
A resumed stream replays retained events in order. A fresh snapshot,
including one after a reset, MUST include each live model once, before
its outputs. Snapshot records omit the cursor and timestamp. Snapshots
MUST omit patches.

The [Effect module](../../../../packages/host-protocol/src/experimental/features/model.ts)
defines the records and events.
