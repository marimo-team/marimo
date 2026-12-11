# Host request traces

When an editor presses Stop, `runtime.interrupt.requested` tells notebook
readers that the host accepted the interrupt request. The cell can still be
running when the event arrives. Its execution record reports the outcome.
The interrupt operation is stable. The trace event is experimental, so its
name and payload can change between releases.

Start marimo with `marimo --trace-host-events edit notebook.py` to publish
the trace. Unfiltered notebook readers and readers that select
`kinds=runtime` receive it. Here the editor sent `stop-1` as its
idempotency key.

```text
id: e421-17
event: runtime.interrupt.requested
data: {"request":{"runtime_id":"r1"},"request_id":"stop-1","time":"2026-10-01T09:20:10Z"}
```

A rejected request produces no trace. Retrying an accepted request within
the retry window reuses its response and produces no additional trace.
Readers can resume from a cursor to receive retained traces. A fresh
snapshot contains current state and omits past requests.
