/* Copyright 2026 Marimo. All rights reserved. */

import { Schema } from "effect";
import { Cursor, event } from "../../internal/events.ts";
import { RuntimeId, Timestamp } from "../../model/Ids.ts";
import { defineFeature } from "../defineFeature.ts";

export const RuntimeInterruptRequested = Schema.Struct({
  runtime_id: RuntimeId,
}).annotate({ identifier: "RuntimeInterruptRequested" });

const data = Schema.Struct({
  request: RuntimeInterruptRequested,
  request_id: Schema.String,
  time: Timestamp,
}).annotate({ identifier: "RuntimeInterruptRequestedMessage" });

export default defineFeature({
  notebook: {
    events: [
      event("runtime.interrupt.requested", data, {
        id: Schema.optionalKey(Cursor),
        debug: true,
        kind: "runtime",
      }).annotate({
        identifier: "RuntimeInterruptRequestedEvent",
        description:
          "The host accepted an interrupt for this runtime. Emitted when host event tracing is enabled.",
      }),
    ],
  },
});
