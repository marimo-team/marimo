/* Copyright 2026 Marimo. All rights reserved. */

import { Schema } from "effect";
import { HttpApiEndpoint, HttpApiSchema, OpenApi } from "effect/http-api";
import * as P from "../../api/Parameters.ts";
import { Integer } from "../../internal/schema.ts";
import * as Problems from "../../Problems.ts";
import { JsonValue } from "../../model/Events.ts";
import { defineFeature } from "../defineFeature.ts";

export const ModelId = Schema.String.check(
  Schema.isPattern(/^(?!\.{1,2}$)[^/]+$/u),
)
  .annotate({
    description:
      "Opaque path segment within a notebook. Excludes slashes and dot segments.",
  })
  .pipe(Schema.brand("ModelId"))
  .annotate({ identifier: "ModelId" });

const Members = Schema.Record(Schema.String, JsonValue);

const digit = "[0-9a-zA-Z+/]";
// Nested quantifiers in the default JSON Schema pattern exhaust V8’s stack on large buffers.
// A bare $ also matches before a final newline in Python.
const base64Pattern = `^(?:${digit.repeat(4)})*(?:${digit}{2}==|${digit}{3}=)?(?![\\s\\S])`;
const Base64Buffer = Schema.String.check(
  Schema.isBase64({ toJsonSchema: () => ({ pattern: base64Pattern }) }),
).annotate({
  identifier: "Base64Buffer",
});

const BufferPath = Schema.Array(
  Schema.Union([
    Schema.String,
    Integer.check(Schema.isGreaterThanOrEqualTo(0)),
  ]),
).check(Schema.isMinLength(1));

const ModelVersion = Integer.check(Schema.isGreaterThanOrEqualTo(1));

const StateBuffers = {
  buffers: Schema.optionalKey(
    Schema.Array(Base64Buffer).annotateKey({
      description: "Base64-encoded bytes, one buffer per path in buffer_paths.",
    }),
  ),
  buffer_paths: Schema.optionalKey(
    Schema.Array(BufferPath).annotateKey({
      description:
        "Paths from state to binary values. Each starts with a field name. Omit binary object fields and use null for binary array entries. A patch replaces each affected top-level field, including its buffers.",
    }),
  ),
};

export const Model = Schema.Struct({
  version: ModelVersion.annotateKey({
    default: 1,
    description:
      "Host-assigned version within this model lifetime. Starts at 1 and advances on each replacement or patch.",
  }),
  id: ModelId,
  contract: Schema.String.check(Schema.isMinCodePoints(1)).annotateKey({
    description:
      "Name and version of the widget contract, such as marimo.ui.slider.v1.",
  }),
  config: Members.annotateKey({
    description: "Configuration that the widget received at construction.",
  }),
  state: Members.annotateKey({
    description: "Current state shared by all views of the widget.",
  }),
  ...StateBuffers,
}).annotate({
  identifier: "Model",
  description:
    "One record per widget, independent of how many views display it.",
});

export const ModelPatch = Schema.Struct({
  version: ModelVersion.annotateKey({
    default: 1,
    description: "Version of the model after applying this patch.",
  }),
  id: ModelId,
  state: Members.annotateKey({
    description:
      "Changed top-level fields. Each value replaces the previous value, including when it is null.",
  }),
  ...StateBuffers,
}).annotate({ identifier: "ModelPatch" });

const MessageFields = {
  content: JsonValue.annotateKey({
    description: "Message content defined by the widget contract.",
  }),
  buffers: Schema.optionalKey(
    Schema.Array(Base64Buffer).annotateKey({
      description: "Base64-encoded binary buffers in message order.",
    }),
  ),
};

export const ModelPost = Schema.Struct({
  id: ModelId,
  ...MessageFields,
}).annotate({ identifier: "ModelPost" });

export const ModelSendRequest = Schema.Struct(MessageFields).annotate({
  identifier: "ModelSendRequest",
});

const ModelPath = { notebookId: P.NotebookId, modelId: ModelId };
const ModelKeys = { notebookId: "notebook_id", modelId: "model_id" } as const;
const ModelParams = Schema.Struct(ModelPath).pipe(Schema.encodeKeys(ModelKeys));
const ModelErrors = [
  ...Problems.Mutation.members,
  Problems.NoRuntimeProblem,
] as const;

export const Send = HttpApiEndpoint.post(
  "send",
  "/notebooks/:notebook_id/models/:model_id/messages",
  {
    params: ModelParams,
    headers: P.idempotent,
    payload: ModelSendRequest,
    success: [
      Schema.Void.pipe(HttpApiSchema.status(202)).annotateKey({
        description: "The runtime queue accepted the message.",
      }),
    ],
    error: ModelErrors,
  },
)
  .annotate(OpenApi.Identifier, "model.send")
  .annotate(OpenApi.Summary, "Queue a message for a model")
  .annotate(
    OpenApi.Description,
    "Return after queue admission. Only messages from the runtime appear on the stream as model.posted.",
  );

export const ModelCallRequest = Members.annotate({
  identifier: "ModelCallRequest",
  description: "Named arguments for the function registered on this model.",
});

export const Invoke = HttpApiEndpoint.post(
  "invoke",
  "/notebooks/:notebook_id/models/:model_id/calls/:function",
  {
    params: Schema.Struct({
      ...ModelPath,
      function: Schema.NonEmptyString,
    }).pipe(Schema.encodeKeys(ModelKeys)),
    headers: P.idempotent,
    payload: ModelCallRequest,
    success: [
      JsonValue.pipe(HttpApiSchema.status(200)).annotateKey({
        description:
          "The function's JSON result, returned directly to the caller.",
      }),
    ],
    error: ModelErrors,
  },
)
  .annotate(OpenApi.Identifier, "model.call")
  .annotate(OpenApi.Summary, "Call a registered model function")
  .annotate(
    OpenApi.Description,
    "Pass the request body as named arguments. The result is private to the caller and does not appear on the notebook stream.",
  );

export const ModelWriteRequest = Schema.Struct({
  state: Members.annotateKey({
    description: "Top-level fields to write together.",
  }),
  ...StateBuffers,
}).annotate({ identifier: "ModelWriteRequest" });

export const ModelWriteResponse = Schema.Struct({
  version: ModelVersion.annotateKey({
    description:
      "Model version at confirmation, even when nothing changed. A replica has caught up when it reaches this version or later.",
  }),
  patched: Schema.Boolean.annotateKey({
    description:
      "Whether the host published a model.patched event for this write.",
  }),
  state: Members.annotateKey({
    description:
      "Confirmed values for all requested fields, including unchanged ones.",
  }),
  ...StateBuffers,
}).annotate({ identifier: "ModelWriteResponse" });

export const Write = HttpApiEndpoint.patch(
  "write",
  "/notebooks/:notebook_id/models/:model_id",
  {
    params: ModelParams,
    headers: P.idempotent,
    payload: ModelWriteRequest,
    success: [
      ModelWriteResponse.pipe(HttpApiSchema.status(200)).annotateKey({
        description: "The runtime accepted the write.",
      }),
    ],
    error: ModelErrors,
  },
)
  .annotate(OpenApi.Identifier, "model.write")
  .annotate(OpenApi.Summary, "Write model state")
  .annotate(
    OpenApi.Description,
    "Wait for the runtime to accept or reject the write. Only changed fields appear in model.patched. Dependent cells may still be running when the response arrives.",
  );

export default defineFeature({
  notebook: { endpoints: [Write, Invoke, Send] },
  objects: [
    {
      kind: "model",
      put: Model,
      patch: ModelPatch,
      post: ModelPost,
      streams: ["notebook"],
      delete: true,
    },
  ],
});
