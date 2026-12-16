/* Copyright 2026 Marimo. All rights reserved. */

import { Schema } from "effect";
import { JsonValue } from "../../model/Events.ts";
import { defineFeature } from "../defineFeature.ts";

export const ModelId = Schema.String.check(Schema.isMinCodePoints(1))
  .annotate({
    description: "Opaque identifier for one model within a notebook.",
  })
  .pipe(Schema.brand("ModelId"))
  .annotate({ identifier: "ModelId" });

const Members = Schema.Record(Schema.String, JsonValue);

export const Model = Schema.Struct({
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
}).annotate({
  identifier: "Model",
  description:
    "One record per widget, independent of how many views display it.",
});

export const ModelPatch = Schema.Struct({
  id: ModelId,
  state: Members.annotateKey({
    description:
      "Changed top-level fields. Each value replaces the previous value, including when it is null.",
  }),
}).annotate({ identifier: "ModelPatch" });

export default defineFeature({
  objects: [
    {
      kind: "model",
      put: Model,
      patch: ModelPatch,
      streams: ["notebook"],
      delete: true,
    },
  ],
});
