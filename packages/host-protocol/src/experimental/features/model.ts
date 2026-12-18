/* Copyright 2026 Marimo. All rights reserved. */

/** Widget state, readable without a mounted view. */

import { Schema } from "effect";
import { Cursor, event } from "../../internal/events.ts";
import { JsonValue } from "../../model/Events.ts";
import { Timestamp } from "../../model/Ids.ts";
import { defineFeature } from "../defineFeature.ts";

export const ModelId = Schema.String.check(Schema.isMinCodePoints(1))
  .annotate({
    description:
      "Identifies one model. The runtime assigns it when the model is constructed, and no later model in the notebook receives the same id, including after a runtime restart. Opaque: clients compare ids and never parse them.",
  })
  .pipe(Schema.brand("ModelId"))
  .annotate({ identifier: "ModelId" });

const Members = Schema.Record(Schema.String, JsonValue);

export const Model = Schema.Struct({
  id: ModelId,
  contract: Schema.String.check(Schema.isMinCodePoints(1)).annotateKey({
    description:
      "Names the published definition of this model's `config`, `state`, and functions, such as `marimo.ui.slider.v1`. Producers use a namespace they control and a major version. Clients keep a model whose contract they do not recognize and do not write to it.",
  }),
  config: Members.annotateKey({
    description:
      "What the model was constructed with, as its contract defines. Clients cannot write it.",
  }),
  state: Members.annotateKey({
    description:
      "The model's current state, as its contract defines. Clients request changes with `model.update`.",
  }),
}).annotate({
  description:
    "The state of one widget, which exists whether or not a client is\nshowing it. A host retains one record per model and removes it with\nthe execution that last reported it, or when the runtime stops. The\noutput of an execution refers to a model by id.\n",
  identifier: "Model",
});

export const ModelOutcome = Schema.Literals(["applied", "failed"]).annotate({
  description:
    "Whether the runtime applied a state change. `applied` carries the state as requested. `failed` carries the state the runtime still holds for the same members, and nothing changed.",
  identifier: "ModelOutcome",
});

export const ModelUpdate = Schema.Struct({
  id: ModelId,
  outcome: ModelOutcome,
  state: Members.annotateKey({
    description:
      "The members the change named. Each replaces the member of the same name in the retained record; members it omits are unchanged.",
  }),
}).annotate({
  description:
    "The outcome of one state change, whether a client requested it or\nthe runtime's own code made it.\n",
  identifier: "ModelUpdate",
});

export const ModelUpdateRequested = Schema.Struct({
  id: ModelId,
  state: Schema.optionalKey(Members),
}).annotate({
  description:
    "An accepted write with the complete state object submitted by the caller.",
  identifier: "ModelUpdateRequested",
});

const requestId = Schema.String.annotateKey({
  description: "The idempotency key of the request that caused this event.",
});

// An occurrence has no snapshot form, so it always carries its emission time.
function occurrence<
  const Name extends string,
  const Fields extends Schema.Struct.Fields,
  const Key extends Schema.Constraint,
>(name: Name, fields: Fields, identifier: string, key: Key) {
  const data = Schema.Struct({
    ...fields,
    request_id: key,
    time: Timestamp.annotateKey({
      description: "When the host published this event. Preserved on replay.",
    }),
  }).annotate({
    description: `The data of a \`${name}\` event.`,
    identifier: `${identifier}Message`,
  });
  const schema = event(name, data, {
    id: Schema.optionalKey(Cursor),
  }).annotate({
    description: `The \`${name}\` event, carried by the notebook stream.`,
    identifier: `${identifier}Event`,
  });
  return { name, schema };
}

export default defineFeature({
  objects: [
    {
      kind: "model",
      schema: Model,
      streams: ["notebook"],
      removable: true,
    },
  ],
  notebook: {
    events: [
      occurrence(
        "model.update.requested",
        { request: ModelUpdateRequested },
        "ModelUpdateRequested",
        requestId,
      ),
      occurrence(
        "model.update",
        { update: ModelUpdate },
        "ModelUpdate",
        Schema.optionalKey(requestId),
      ),
    ],
  },
});
