# Start an embedded editor on the first Run

Use deferred startup when a trusted embedding page has a saved notebook and can
start or join a marimo edit server on demand. Serve the frontend assets separately
from the runtime. Render the page in edit mode with a NotebookV1 snapshot and,
optionally, a matching SessionV1. Install the following object before loading
the frontend module. An embedder that calls `mount` directly can pass the object
as its third argument.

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

The host implements `startOrJoinEditor`. Check permissions, handle concurrent
editors and return the ready server's HTTP base URL. Bind the key to the notebook
and revision the reader saw. Keep the page mounted during admission and respect
the abort signal on navigation. Return credentials through the callback only.
Keep user-provided HTML separate from this trusted page.

The preview shows read-only source, plain text, sandboxed HTML and PNG or JPEG
results. It opens no runtime connections. The Run button and configured cell
Run shortcut share admission. Failed admission leaves the preview available.
The frontend checks `/health?deferred=1` before connecting. An incompatible server
or a server in app mode cannot receive a deferred Run.

The editor opens its session stream with `auto_instantiate=false` so a new kernel
does not run the whole notebook on attach. The user's configuration and existing
kernels are unchanged. Once the document and runtime are ready, the editor checks
cell order, identities, code, names and configuration, then submits one Run with
the selected cell's live ETag. Review the live notebook if the saved cells changed
or the request outcome is unknown. Reconnecting never replays the gesture.
