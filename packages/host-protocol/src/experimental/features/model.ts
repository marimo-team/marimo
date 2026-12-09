/* Copyright 2026 Marimo. All rights reserved. */

/** Widget state and messages, readable and writable without a mounted view. */

import { Schema } from "effect";
import { HttpApiEndpoint, HttpApiSchema, OpenApi } from "effect/http-api";
import * as P from "../../api/Parameters.ts";
import { Cursor, event } from "../../internal/events.ts";
import { JsonValue } from "../../model/Events.ts";
import { NotebookId, Timestamp } from "../../model/Ids.ts";
import * as Problems from "../../Problems.ts";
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
    description: "The confirmed values of the members named by the write.",
  }),
}).annotate({
  description:
    "The outcome of one write. If state changed, the host first publishes\nthe full model record with the same request key, when present.\n",
  identifier: "ModelUpdate",
});

const Buffers = Schema.Array(Schema.String).annotateKey({
  description: "Binary data that accompanies the message, each base64-encoded.",
});

export const ModelPayload = Schema.Struct({
  id: ModelId,
  payload: JsonValue.annotateKey({
    description:
      "What the runtime sent, defined by the message contract it names. Hosts deliver it without reading it.",
  }),
  buffers: Schema.optionalKey(Buffers),
}).annotate({
  description:
    "One message from the runtime to the views of a model. It is replayed\nwhile event history is retained and never appears in a snapshot.\n",
  identifier: "ModelPayload",
});

export const ModelUpdateRequested = Schema.Struct({
  id: ModelId,
  state: Schema.optionalKey(Members),
}).annotate({
  description:
    "An accepted write with the complete state object submitted by the caller.",
  identifier: "ModelUpdateRequested",
});

export const ModelSendRequested = Schema.Struct({
  id: ModelId,
  message: Schema.optionalKey(JsonValue),
  buffers: Schema.optionalKey(Buffers),
}).annotate({
  description:
    "An accepted send with the original message and any supplied buffers. RPC calls include the function name and complete args object.",
  identifier: "ModelSendRequested",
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

export const UpdateModelRequest = Schema.Struct({
  state: Members.annotateKey({
    description:
      "The members to change. Each replaces the member of the same name; members left out are unchanged, and null is a value.",
  }),
}).annotate({
  description: "A change to some members of a model's state.",
  identifier: "UpdateModelRequest",
});

export const SendModelRequest = Schema.Struct({
  message: JsonValue.annotateKey({
    description:
      "The message defined by the named contract. The host publishes the original message on acceptance.",
  }),
  buffers: Schema.optionalKey(Buffers),
}).annotate({
  description: "A message for a model.",
  identifier: "SendModelRequest",
});

export const ModelAccepted = Schema.Struct({
  id: ModelId,
  request_id: Schema.String.annotateKey({
    description:
      "The request's `Idempotency-Key`, which the events it causes carry.",
  }),
}).annotate({
  description:
    "Acknowledges that the host accepted a request for a model. The outcome arrives on the notebook stream.",
  identifier: "ModelAccepted",
});

const model = Schema.Struct({ notebookId: NotebookId, modelId: ModelId }).pipe(
  Schema.encodeKeys({ notebookId: "notebook_id", modelId: "model_id" }),
);

export const Update = HttpApiEndpoint.post(
  "updateModel",
  "/notebooks/:notebook_id/models/:model_id/update",
  {
    params: model,
    headers: P.idempotent,
    payload: UpdateModelRequest,
    success: [
      ModelAccepted.pipe(HttpApiSchema.status(202)).annotateKey({
        description:
          "The change was accepted. Its outcome arrives as `model.update`.",
      }),
    ],
    error: [...Problems.Mutation.members, Problems.NoRuntimeProblem],
  },
)
  .annotate(OpenApi.Identifier, "model.update")
  .annotate(OpenApi.Summary, "Change a model's state")
  .annotate(
    OpenApi.Description,
    "Asks the runtime to change some members of a model's state. The\nresponse acknowledges the request, not the change: the retained\nrecord keeps its state until the runtime reports the outcome. Acceptance publishes one `model.update.requested` with the submitted state before its effects. Every\naccepted request produces exactly one `model.update` event with this\nrequest's key, sent to every attachment including the sender, and\nhosts do not merge accepted requests. The outcome is `applied`, also\nwhen the value did not change, or `failed`, when the runtime could\nnot use the value or the model's object no longer exists. A failed\nchange alters nothing.\n\nHosts do not validate the state against the model's contract. An id\nthat names no retained model is `not-found`, including the id of a\nmodel that was removed. If the notebook has no runtime, the host\nanswers `no-runtime`.\n",
  );

export const Send = HttpApiEndpoint.post(
  "sendModel",
  "/notebooks/:notebook_id/models/:model_id/send",
  {
    params: model,
    headers: P.idempotent,
    payload: SendModelRequest,
    success: [
      ModelAccepted.pipe(HttpApiSchema.status(202)).annotateKey({
        description:
          "The message was accepted. Any reply arrives as `model.message`.",
      }),
    ],
    error: [...Problems.Mutation.members, Problems.NoRuntimeProblem],
  },
)
  .annotate(OpenApi.Identifier, "model.send")
  .annotate(OpenApi.Summary, "Send a message to a model")
  .annotate(
    OpenApi.Description,
    "HTTP 202 acknowledges acceptance. The host publishes one `model.send.requested` with the submitted message and any supplied buffers before any kernel message. For RPC calls the event includes the function name and complete arguments. RPC replies carry the request key. Custom sends have no terminal reply.\n\nAn id that names no retained model is `not-found`. If the notebook\nhas no runtime, the host answers `no-runtime`.\n",
  );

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
    endpoints: [Update, Send],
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
      occurrence(
        "model.send.requested",
        { request: ModelSendRequested },
        "ModelSendRequested",
        requestId,
      ),
      occurrence(
        "model.message",
        { message: ModelPayload },
        "ModelPayload",
        Schema.optionalKey(requestId),
      ),
    ],
  },
});
