# Experimental host protocol features

Use the experimental entrypoint to build a host or client with features such as
[document analysis](analysis/spec.md), [custom event publication](emit/spec.md),
and [widget models](model/spec.md).
These features may change between releases.

```ts
import { Host, Schemas } from "@marimo-team/host-protocol/experimental";
```

Pass `--experimental` to [print the same contract as OpenAPI](../README.md#get-the-openapi-document).

## Add a feature

Create a module in `packages/host-protocol/src/experimental/features/`. If the
module defines a notebook endpoint called `Preview`, its default export can
contribute just that route.

```ts
import { defineFeature } from "../defineFeature.ts";

export default defineFeature({ notebook: { endpoints: [Preview] } });
```

Import the module in the [experimental entrypoint](../../../packages/host-protocol/src/experimental/index.ts)
and add it to the `features` list.
A host that offers the route supplies its handler. Use the catalog group for
host-wide routes.

Expose schemas that consumers need to construct or decode through
[Schemas.ts](../../../packages/host-protocol/src/experimental/Schemas.ts).

Keep the spec, fixtures, and conformance tests under
`protocols/host/experimental/<feature>/`, then [regenerate and check the bindings](../README.md#change-a-contract).

### Publish an object

Declare the full record with `put`, as in
[analysis.ts](../../../packages/host-protocol/src/experimental/features/analysis.ts).
Add `patch`, `post`, or `delete` as needed. For example, a feature could
publish a `model` that supports all four events.

```ts
export default defineFeature({
  objects: [
    {
      kind: "model",
      streams: ["notebook"],
      put: Model,
      patch: ModelPatch,
      post: ModelPost,
      delete: true,
    },
  ],
});
```

`kinds=model` selects all four events on the notebook stream.

| Declaration | When to use it | Event | Field |
| --- | --- | --- | --- |
| `put` | Publish a new model or replace its full record. | `model` | `data.model` |
| `patch` | Send the model ID and only the fields that changed. | `model.patched` | `data.patch` |
| `post` | Send a message without changing the model's state. | `model.posted` | `data.message` |
| `delete` | Tell clients to discard the model by ID. | `model.removed` | `data.id` |

Give each payload a distinct named schema. Reuse `Model.fields.id` in
`ModelPatch` and `ModelPost`. Set `delete: true` only if the host can remove
a model independently.

Apply each patch to the stored record before publishing it. A fresh snapshot
contains the full model with its latest state. Patches and messages arrive
only on the live stream or during replay.
