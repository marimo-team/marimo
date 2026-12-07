# Models

A **model** is the state of one widget. It exists whether or not a client is
showing it, so a client without a view can read a slider's value and change it.
The output of an execution refers to a model by id, and a client places a view
there.

A model names a **contract**, such as `marimo.ui.slider.v1`, that defines its
`config`, its `state`, and the functions it offers. Hosts deliver records without interpreting their contents. Clients MUST keep a model whose contract
they do not recognize and MUST NOT write to it.

The [slider contract](contracts/slider.v1.json) defines the fields for
`marimo.ui.slider.v1`. A slider with explicit steps uses the index of the
selected step as its wire value.

The [table row-selection contract](contracts/table.v1.json) uses source row IDs.
In edit mode a table with stable row IDs and single or multiple row selection
can publish this record. Sorting and filtering in one editor do not change the
meaning of an ID in another editor. Tables that use positions in the current
search result continue to use the existing selection path.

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
`model.removed` alone. A failed or unchanged write publishes only the outcome.

The [Effect module](../../../../packages/host-protocol/src/experimental/features/model.ts) defines the record, update operation, and event formats.
The [examples](fixtures/) show complete requests and events.
