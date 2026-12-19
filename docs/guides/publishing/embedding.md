# Embed in other webpages

There are various ways to embed marimo notebooks in other webpages, such
as web documentation, educational platforms, or static sites in general.

## molab (recommended)

The easiest way to embed interactive notebooks is with [molab](../molab.md).
Click the "Share" button on molab previews of [notebooks from
GitHub](../molab.md/#mirror-notebooks-from-github) to get an iframe snippet
you can copy into your own webpages; or, construct embeddable URLs
[from notebook source code](../molab.md#embed-from-source-code). This is what
we do throughout this documentation website.

See the [molab embedding docs](../molab.md#embed-in-other-webpages) for a
complete walkthrough, and the below for a a simple example.

/// tab | Code

```html
<iframe
    src="https://marimo.app/github/marimo-team/gallery-examples/blob/main/notebooks/math/cellular-automaton-art.py/wasm?embed=true"
    sandbox="allow-scripts allow-same-origin allow-downloads allow-popups allow-forms"
    allow="microphone"
    allowfullscreen
    loading="lazy"
>
</iframe>
```

///

/// tab | Live Example

<div class="demo-container">
    <iframe
        src="https://marimo.app/github/marimo-team/gallery-examples/blob/main/notebooks/math/cellular-automaton-art.py/wasm?embed=true"
        class="demo large"
        sandbox="allow-scripts allow-same-origin allow-downloads allow-popups allow-forms"
        allow="microphone"
        allowfullscreen
        loading="lazy"
    >
    </iframe>
</div>

///


## Self-hosted options

If you need to self-host, you can also embed notebooks by:

* Hosting on [GitHub Pages](github.md#publish-to-github-pages) or [self-hosting WASM HTML](self_host_wasm.md),
  and iframing the published notebook.
* Using [marimo islands](../exporting/webassembly_html.md#embed-marimo-outputs-in-html-using-islands) to embed individual cell outputs directly in your HTML pages.

## Export the current notebook source from a WASM editor

To give your host page the current Python notebook source, authorize the
page's origin when you publish the editable WASM notebook.

```bash
marimo export html-wasm notebook.py --mode edit -o my-notebook \
  --source-export-parent-origin https://host.example.org
```

Use the value of `window.location.origin` from the host page, including any
nondefault port. For a custom WASM editor deployment, set
`sourceExportParentOrigin` in the editor's mount configuration. Serve the
export over HTTP(S). If you sandbox the iframe, include `allow-scripts` and
`allow-same-origin`.

Listen for `marimo:editor-ready` before adding the iframe to the page. The
iframe can finish loading while Pyodide is still starting. Once the initial
notebook snapshot is available, the editor tells the authorized parent which
exports it supports. Refresh your available actions on each ready event,
including after a reconnect.

To request an advertised export, send a message to the iframe's window with
`postMessage`. Use the iframe's origin as the target origin. Check the origin,
source window, message type, version, and request ID on the reply. The editor
accepts requests only from its direct parent at the configured origin.

```javascript
const notebookUrl = new URL("https://notebooks.example.org/my-notebook/index.html");

const iframe = document.createElement("iframe");
iframe.src = notebookUrl.href;
iframe.title = "Notebook editor";

let capabilities = new Set();
window.addEventListener("message", (event) => {
  const ready = event.data;
  if (
    event.origin === notebookUrl.origin &&
    event.source === iframe.contentWindow &&
    ready?.type === "marimo:editor-ready" &&
    ready.version === 1 &&
    Array.isArray(ready.capabilities)
  ) {
    capabilities = new Set(ready.capabilities);
  }
});
document.body.append(iframe);

let nextRequestId = 0;

// Call from a host action after the editor is ready.
function exportNotebookSource() {
  const editor = iframe.contentWindow;
  if (!editor || !capabilities.has("export-notebook-source")) {
    return Promise.reject(new Error("Notebook source export is unavailable"));
  }
  const requestId = String(++nextRequestId);
  const listener = new AbortController();

  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => {
      listener.abort();
      reject(new Error("The notebook editor did not reply"));
    }, 30_000);

    window.addEventListener("message", (event) => {
      const reply = event.data;
      if (
        event.origin !== notebookUrl.origin ||
        event.source !== editor ||
        reply?.type !== "marimo:export-notebook-source:response" ||
        reply.version !== 1 ||
        reply.requestId !== requestId
      ) {
        return;
      }
      clearTimeout(timeout);
      listener.abort();
      if (reply.ok) {
        resolve({ filename: reply.filename, contents: reply.contents });
      } else {
        reject(new Error(reply.error));
      }
    }, { signal: listener.signal });

    editor.postMessage({
      type: "marimo:export-notebook-source",
      version: 1,
      requestId,
    }, notebookUrl.origin);
  });
}
```

Version 1 uses these message shapes.

```typescript
type EditorReadyEvent = {
  type: "marimo:editor-ready";
  version: 1;
  capabilities: ("export-notebook-source" | "export-notebook-workspace")[];
};

type NotebookSourceExportRequest = {
  type: "marimo:export-notebook-source";
  version: 1;
  requestId: string; // Nonempty and unique among pending requests.
};

type NotebookSourceExportResponse = {
  type: "marimo:export-notebook-source:response";
  version: 1;
  requestId: string;
} & (
  | { ok: true; filename: string; contents: string }
  | { ok: false; error: "export-failed" }
);
```

The reply contains editable `.py` notebook source, including pending edits to
cells that have never run. You can write `contents` to a new file and open it
with `marimo edit`. An export leaves the original file and its save state
intact. Layout changes enter the notebook source when the editor saves them.
Copy any companion files separately.

The editor ignores unauthorized and malformed requests. A request sent before
the editor is ready may time out or return `export-failed`. A busy WASM worker
can delay the reply. Read-only WASM exports and server-backed editors leave this
API disabled.

## Export a WASM notebook and its workspace as a ZIP

To include data files and helper modules in a copy, opt in to workspace export
when you publish the editor. The same parent origin authorizes both requests.

```bash
marimo export html-wasm notebook.py --mode edit -o my-notebook \
  --source-export-parent-origin https://host.example.org --workspace-export \
  --workspace-export-exclude data/private
```

The ZIP contains the live notebook source and files from the notebook's
original directory in the WASM filesystem. Added and modified files are
included with their relative paths. The editor skips symbolic links and entries
named `.venv`, `.cache`, `node_modules`, `__pycache__`, or `.git` anywhere in the
workspace, along with marimo's cache and saved source mirror.

The editor also skips common credential files and directories at any depth.
It matches `.env`, `.env.*`, `.envrc`, `.aws`, `.ssh`, `.git-credentials`,
`.netrc`, `.npmrc`, and `.pypirc` case-insensitively. These filters only check
names. Secrets in the notebook or other files can still reach the authorized
parent. Repeat `--workspace-export-exclude` for additional files or directories.

Workspace-enabled exports use a new browser storage area for each notebook page
path. Serve each notebook at a distinct path. Changing only the query string
or fragment reuses the same workspace. Files from the older shared
browser workspace need to be copied into the new workspace separately.
For a custom WASM editor deployment, set `workspaceExport: { exclude: [] }`
in the editor's mount configuration. Use paths relative to the notebook's
original directory in `exclude`. Custom WASM controllers must mount the
`workspaceDirectory` passed to `mountFilesystem` in both workers.

Offer a workspace copy only when the ready event includes
`export-notebook-workspace`. Use the same `postMessage` flow and reply checks
as for source export. Send
`marimo:export-notebook-workspace` as the request type and expect
`marimo:export-notebook-workspace:response` as the response type.

```typescript
type NotebookWorkspaceExportRequest = {
  type: "marimo:export-notebook-workspace";
  version: 1;
  requestId: string;
};

type NotebookWorkspaceExportResponse = {
  type: "marimo:export-notebook-workspace:response";
  version: 1;
  requestId: string;
} & (
  | { ok: true; filename: string; notebookPath: string; archive: Blob }
  | { ok: false; error: "export-failed" }
);
```

On success, use `archive` as an `application/zip` Blob. `notebookPath` gives
the editable notebook's relative path inside the ZIP. The editor returns
`export-failed` if an export exceeds 32 MiB before compression or visits more
than 2,048 workspace entries. An editor configured for source export
alone ignores workspace requests.

## Iframe sandbox configuration

When embedding marimo notebooks in sandboxed iframes, proper configuration is essential for full functionality. marimo is designed to gracefully degrade when certain features are restricted, but understanding these requirements will help you provide the best experience.

### Required sandbox attributes

For marimo to function properly in an iframe, you need this **minimum** sandbox attribute:

```html
<iframe
  src="https://marimo.app/github/marimo-team/gallery-examples/blob/main/notebooks/math/cellular-automaton-art.py/wasm"
  sandbox="allow-scripts"
  width="100%"
  height="600"
></iframe>
```

* **`allow-scripts`**: Required for JavaScript execution (essential for marimo to run)

!!! note "Basic Functionality"
    With only `allow-scripts`, marimo will work but with limitations: WebSocket connections will function, but storage will be in-memory only (state resets on page reload), and clipboard access will use browser prompts instead of the clipboard API.

### Recommended sandbox attributes

For the best user experience, include these additional attributes:

```html
<iframe
  src="https://marimo.app/github/marimo-team/gallery-examples/blob/main/notebooks/math/cellular-automaton-art.py/wasm"
  sandbox="allow-scripts allow-same-origin allow-downloads allow-popups allow-forms"
  allow="microphone"
  allowfullscreen
  width="100%"
  height="600"
></iframe>
```

**Additional Attributes:**

* **`allow-same-origin`**: Enables persistent storage (localStorage) and full clipboard API. Only use this if you trust the content of the iframe or the iframe URL is hosted on a different domain.
* **`allow-downloads`**: Enables downloading notebook outputs, data exports, and screenshots
* **`allow-popups`**: Allows opening links and notebooks in new tabs
* **`allow-forms`**: Enables form submissions, required for interactive UI elements like `mo.ui.form`
* **`allowfullscreen`** (attribute, not sandbox): Enables fullscreen mode for slides and outputs

**Permission Policy:**

* **`allow="microphone"`**: Required for `mo.ui.microphone()` widget functionality

!!! tip "Security Considerations"
    Only use `allow-same-origin` with trusted content or the iframe URL is hosted on a different domain. Combining `allow-scripts` and `allow-same-origin` allows the iframe to remove the sandbox attribute entirely, making the iframe as powerful as if it weren't sandboxed at all.

### Full example

A complete, copy-pasteable example with all recommended settings:

```html
<iframe
  src="https://marimo.app/github/marimo-team/gallery-examples/blob/main/notebooks/math/cellular-automaton-art.py/wasm?embed=true&mode=read"
  sandbox="allow-scripts allow-same-origin allow-downloads allow-popups allow-forms allow-downloads-without-user-activation"
  allow="microphone"
  allowfullscreen
  width="100%"
  height="600"
  style="border: 1px solid #ddd; border-radius: 8px;"
></iframe>
```
