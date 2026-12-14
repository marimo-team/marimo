# Start an embedded editor on the first Run

Serve the frontend independently of the runtime. Mount in edit mode with a
saved NotebookV1 and optional matching SessionV1. Pass the host as the third
argument to `mount` or set it before loading the frontend module.

```ts
window.__MARIMO_DEFERRED__ = {
  notebookKey: savedRevision,
  async open(signal) {
    const editor = await startOrJoinEditor(signal);
    return {
      notebookKey: editor.revision,
      url: editor.runtimeUrl,
      serverToken: editor.serverToken,
    };
  },
};
```

The trusted host implements `startOrJoinEditor`. Check permissions, resolve
concurrent edits and return the ready server’s HTTP base URL. Bind the key to
the notebook and revision. Keep the frame mounted, honor cancellation and
pass credentials only through the callback. Isolate user HTML from this page.

The preview shows read-only source and saved text, sandboxed HTML, PNG and
JPEG outputs without contacting the runtime. **Run** or its keyboard shortcut
calls `open`. A key mismatch, failed admission or failed capability check
leaves the preview available for retry.

The editor requires `deferred: true` from `GET /health?deferred=1` within
10 seconds. It connects with `auto_instantiate=false` to skip startup execution
on a new kernel. Existing kernels keep their state.

Once the runtime is ready, marimo compares cell order, IDs, code, names and
configuration. If they match, it submits the selected cell’s live ETag once.
If cells changed or the reply was lost, review the live editor before running
again. Reconnecting never replays the request.
