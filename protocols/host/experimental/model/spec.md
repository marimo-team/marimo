# Models

A **model** is the state of one widget. It exists whether or not a client is
showing it, so a client without a view can read a slider's value.
The output of an execution refers to a model by id, and a client places a view
there.

A model names a **contract**, such as `marimo.ui.slider.v1`, that defines its
`config`, its `state`, and the functions it offers. Hosts deliver records without interpreting their contents. Clients MUST keep a model whose contract
they do not recognize and MUST NOT write to it.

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

## State updates

Acceptance publishes one `model.update.requested` occurrence with the submitted
state and request key before any effects or outcome. A rejected request publishes
none. An idempotent retry does not repeat the occurrence. Replay delivers the
recorded occurrence and snapshots contain only model records.

A `model.update` event reports the outcome of a state change:

- `applied` carries the members as requested, also when nothing changed.
- `failed` carries the members as the runtime still holds them. Nothing
  changed.

An update replaces each top-level member it names. Members it omits are
unchanged, null is a value, and a member cannot be deleted.

The [Effect module](../../../../packages/host-protocol/src/experimental/features/model.ts) defines the record and event formats.
The [examples](fixtures/) show complete events.
