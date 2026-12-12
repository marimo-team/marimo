# Runtime configuration

Through the notebook settings menu or notebook footer, you can configure how
and when marimo runs cells.

<video controls width="100%" height="100%" align="center" src="/_static/docs-runtime-config.mp4"> </video>

## On startup { #on-startup }

Toggle this setting to control whether marimo notebooks opened with `marimo
edit` automatically run on startup

_When sharing a notebook as an app with `marimo run`, this setting has
no effect._

## On cell change: disabling autorun on cell change (lazy execution)

<video controls width="100%" height="100%" align="center" src="/_static/docs-lazy-execution.mp4"> </video>

By default, when a cell is run or a UI element is interacted with, marimo
automatically runs cells that reference any of its variables. **You can disable
automatic execution of cell's descendants in the notebook settings menu by
setting `"On cell change"` to `"lazy"`.**

When the runtime is lazy, running a cell marks affected cells as stale but
doesn't automatically run them. Lazy evaluation means cells are only run when
their outputs are needed. If you run a cell that has stale ancestors, those
ancestors will also run to make sure your cell doesn't use stale inputs. You
can always click the notebook run button or use the keyboard shortcut to run
all stale cells.

**When should I use lazy evaluation?** Choosing the lazy runtime can be helpful
when working on notebooks with expensive cells.

!!! tip "Tip: speed up expensive notebooks with marimo's smart caching"

    In addition to runtime configuration, marimo also provides [opt-in caching](../../api/caching.md)
    to help you work with expensive or side-effectful notebooks. marimo
    can cache expensive functions in memory and expensive blocks of code to disk,
    letting you skip entire sections of your code and automatically loading
    variables in memory on notebook startup. marimo can also automatically
    cache every executed cell notebook-wide. See [`cache_cells`](#cache-cells)
    below. Read our [caching guide](../../api/caching.md) to learn more.

_When sharing a notebook as an app with `marimo run`, this setting has
no effect._

## Cache cells { #cache-cells }

By default, marimo only caches the functions or code blocks you explicitly
decorate with [`mo.cache`][marimo.cache] or
[`mo.persistent_cache`][marimo.persistent_cache]. You can instead have marimo
attempt to cache every executed cell in the notebook by setting `cache_cells`
in the runtime configuration:

```toml title="pyproject.toml"
[tool.marimo.runtime]
cache_cells = true
```

Set it in `pyproject.toml` as shown above, or in the notebook's PEP 723
metadata. See [Automatic cell
caching](../../api/caching.md#automatic-cell-caching) for how this behaves and
its current limitations.

## On module change

When module autoreloading is enabled, marimo automatically runs cells when you
edit Python files. Based on static analysis, the reloader only runs cells
affected by your edits. The reloader is recursive, meaning that marimo tracks
modifications for modules imported by your notebook's imported modules too.

!!! tip "Why autoreload?"

    Autoreloading enables a workflow that many developers find
    productive: develop complex logic in Python modules, and use the marimo
    notebook as a DAG or main script that orchestrates your logic.

Autoreloading comes in two types:

1. **autorun**: automatically re-runs cells affected by module modification.

<figure>
<video controls loop width="100%" height="100%" align="center" src="/_static/docs-module-reloading.mp4"> </video>
<figcaption align="center">When set to autorun, marimo's reloader automatically run cells when you edit Python files.</figcaption>
</figure>

2. **lazy**: marks cells affected by module modifications as stale, letting you know which cells need to be re-run.

<figure>
<video controls loop width="100%" height="100%" align="center" src="/_static/docs-module-reloading-lazy.mp4"> </video>
<figcaption align="center">When set to lazy, marimo's reloader marks cells as stale when you edit Python files.</figcaption>
</figure>

## Python path

By default, marimo will not add any additional directories to the Python path.
This keeps the behavior of `marimo edit nb.py` and `python nb.py` consistent.

You can add directories to the Python path by setting the `pythonpath` key in
the runtime configuration. These directories will be added to the head of
`sys.path`, similar to how the `PYTHONPATH` environment variable works. This
allows Python to find and import modules from these directories.

```toml title="pyproject.toml"
[tool.marimo.runtime]
pythonpath = ["project/src"]
```

!!! tip "Consider alternatives to path manipulation"

    When possible, it's preferred to avoid path manipulation. If you want to
    work on a module in a separate directory alongside your notebooks, we
    recommend creating a _package_ and including marimo as a project dependency.

    ```sh
    uv init --lib my_package
    cd my_package
    uv add --dev marimo
    uv run marimo edit notebook.py  # my_package is available in notebook environment
    ```

    This will make it easier to share your library code. For multiple packages,
    consider configuring [uv workspaces](https://docs.astral.sh/uv/concepts/projects/workspaces/).

    See our guide on [notebooks in existing
    projects](../package_management/projects.md) for more details.

## GUI event loop { #gui-event-loop }

Desktop GUI libraries (Qt, and libraries built on it such as napari or
MNE-Python) only repaint and respond to input while their own event loop runs.
Since the marimo kernel runs an asyncio event loop, windows opened from a cell
would otherwise freeze. Setting `gui_event_loop` makes the kernel's asyncio
loop also drive the toolkit's event loop, keeping such windows responsive
whenever the kernel is idle:

```toml title="pyproject.toml"
[tool.marimo.runtime]
gui_event_loop = "qt"
```

Currently only `"qt"` is supported. It requires
[`qasync`](https://github.com/CabbageDevelopment/qasync) and a Qt binding
(for example PySide6) in the kernel's environment:

```sh
pip install qasync PySide6
```

The setting takes effect when the kernel starts, so restart the kernel after
changing it.

If several Qt bindings are installed, marimo uses the one named by the
`QT_API` environment variable (for example `QT_API=pyside6`), or else the
first of PyQt5, PyQt6, PySide2 and PySide6 that imports. Set `QT_API` if your
GUI library expects a particular binding, so that only one is loaded.

If the requirements are missing, or no display is available (for example
over SSH without X forwarding), the kernel starts normally with the default
event loop and logs an error.

_This setting only applies when editing a notebook. When running as an app
with `marimo run`, the kernel does not own the process's main thread, which
GUI toolkits require, so the setting is ignored._

!!! warning "Windows freeze while cells run"

    The kernel can only service GUI events between cell runs. While a cell
    (or a chain of reactive descendants) executes synchronous code, open GUI
    windows will not repaint until execution finishes. If you interact with a
    window to record results — marking data, annotating — gate the dependent
    cells on a [`mo.ui.run_button`][marimo.ui.run_button] so they only run
    when you are done.

## Environment variables

### .env files

marimo supports loading environment variables from `.env` files. This is useful for managing configuration that should not be committed to version control, such as API keys or database credentials.

marimo loads the `.env` next to your `pyproject.toml` by default. A notebook with no `pyproject.toml`, such as a [sandboxed notebook](../package_management/sandboxes.md), loads the `.env` next to the notebook instead. marimo skips this default when the notebook is in your home directory. To load several files or a different location, list them in your configuration:

```toml title="pyproject.toml"
[tool.marimo.runtime]
dotenv = [".env", ".env.testing"]
```

Relative paths resolve against the directory holding the `pyproject.toml`, or
against the notebook's directory when not in a project.
The same rule applies to a `dotenv` set in [script
metadata](index.md#script-metadata-configuration). To load no `.env` at all,
set `dotenv = []` in your `pyproject.toml` or script metadata.

Environment variables from your `dotenv` will be surfaced in the UI when creating databases.
