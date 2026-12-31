# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import io
import itertools
import os
import pathlib
import signal
import sys
import threading
import time
import traceback
from copy import copy, deepcopy
from functools import cached_property
from multiprocessing import connection
from typing import (
    TYPE_CHECKING,
    Any,
    NamedTuple,
    assert_never,
    cast,
)
from uuid import uuid4

from marimo import _loggers
from marimo._ast.cell import (
    CellConfig,
    CellImpl,
    ImportedValue,
    ImportWorkspace,
    RuntimeStateType,
)
from marimo._ast.compiler import _build_source_position_map, compile_cell
from marimo._ast.errors import ImportStarError, LazyImportError
from marimo._ast.names import SETUP_CELL_NAME
from marimo._ast.variables import BUILTINS, is_local
from marimo._ast.visitor import ImportData, Name, VariableData
from marimo._config.config_schema import MarimoConfig
from marimo._config.provenance import ConfigPath
from marimo._config.resolver import config_paths
from marimo._config.schema_utils import default_if_unset
from marimo._config.types import ExecutionType, OnCellChangeType
from marimo._core.protocol import ExecutionId, ModelId, Revision
from marimo._dependencies.dependencies import DependencyManager
from marimo._entrypoints.registry import EntryPointRegistry
from marimo._messaging.cell_output import CellChannel
from marimo._messaging.command_output import command_console
from marimo._messaging.context import (
    EXECUTION_CTX,
    RUN_ID_CTX,
    run_id_context,
)
from marimo._messaging.errors import (
    Error,
    ImportStarError as MarimoImportStarError,
    LazyImportError as MarimoLazyImportError,
    MarimoInterruptionError,
    MarimoStrictExecutionError,
    MarimoSyntaxError,
    UnknownError,
)
from marimo._messaging.input import InputReply
from marimo._messaging.notification import (
    CallbackOutputNotification,
    HumanReadableStatus,
    PdbOutputNotification,
    RemoveUIElementsNotification,
    UIElementMessageNotification,
    VariableDeclarationNotification,
    VariableRemoval,
    VariablesNotification,
    VariableValue,
    VariableValuesNotification,
)
from marimo._messaging.notification_utils import (
    CellNotificationUtils,
    broadcast_notification,
)
from marimo._messaging.streams import (
    PdbInput,
    QueuePipe,
    ThreadSafeStderr,
    ThreadSafeStdin,
    ThreadSafeStdout,
    ThreadSafeStream,
)
from marimo._messaging.tracebacks import write_traceback
from marimo._messaging.types import (
    KernelMessage,
    KernelStreams,
    Stderr,
    Stdin,
    Stdout,
    Stream,
)
from marimo._messaging.variables import create_variable_value
from marimo._output.rich_help import mddoc
from marimo._plugins.core.web_component import JSONType
from marimo._plugins.ui._core.ui_element import MarimoConvertValueException
from marimo._runtime import dataflow, handlers, marimo_pdb, patches
from marimo._runtime.agent import Agent
from marimo._runtime.agent_connections import AgentConnections
from marimo._runtime.app_meta import AppMeta
from marimo._runtime.callbacks import (
    CacheCallbacks,
    DatasetCallbacks,
    ExternalStorageCallbacks,
    KernelCallback,
    PackagesCallbacks,
    SecretsCallbacks,
    SqlCallbacks,
    SupportsTeardown,
    cache_cells_enabled,
)
from marimo._runtime.commands import (
    AppMetadata,
    BatchableCommand,
    CodeCompletionCommand,
    CommandMessage,
    CreateNotebookCommand,
    DeleteCellCommand,
    EditCellsCommand,
    ExecuteCellCommand,
    ExecuteStaleCellsCommand,
    InvokeFunctionCommand,
    OutOfBandCommand,
    SetBreakpointsCommand,
    UpdateCellConfigCommand,
    UpdateUIElementCommand,
    UpdateUserConfigCommand,
)
from marimo._runtime.context import (
    ContextNotInitializedError,
    ExecutionContext,
    get_context,
)
from marimo._runtime.context.filename import NOTEBOOK_FILENAME
from marimo._runtime.context.kernel_context import (
    KernelRuntimeContext,
)
from marimo._runtime.context.utils import get_mode
from marimo._runtime.control_flow import MarimoInterrupt
from marimo._runtime.execution import ExecutionAttempt
from marimo._runtime.executor import Executor, resolve_executor
from marimo._runtime.input_override import getpass_override
from marimo._runtime.kernel_request_handlers import KernelRequestHandlers
from marimo._runtime.packages.module_registry import ModuleRegistry
from marimo._runtime.params import CLIArgs, QueryParams
from marimo._runtime.parent_poller import (
    start_parent_poller,
)
from marimo._runtime.redirect_streams import redirect_streams
from marimo._runtime.reload.manager import AutoreloadManager
from marimo._runtime.request_router import RequestRouter
from marimo._runtime.runner import cell_runner, hook_context
from marimo._runtime.runner.hooks import (
    NotebookCellHooks,
    Priority,
)
from marimo._runtime.scratch import SCRATCH_CELL_ID
from marimo._runtime.state import CACHE_LOADER_STATE_CONTEXT, State
from marimo._runtime.win32_interrupt_handler import (
    Win32InterruptHandler,
    ignore_console_ctrl_c,
)
from marimo._secrets.load_dotenv import DotEnvReader
from marimo._session.model import SessionMode
from marimo._session.queue import QueueType
from marimo._sql.bindings import (
    SQLBinding,
    existing_sql_bindings,
    get_sql_bindings,
)
from marimo._sql.engines.duckdb import get_attached_duckdb_catalogs
from marimo._sql.engines.types import (
    EngineCatalog,
    QueryEngine,
    SQLConnectionType,
)
from marimo._sql.get_engines import (
    get_engines_from_variables,
)
from marimo._sql.sql_quoting import (
    quote_qualified_name,
    quote_sql_identifier,
)
from marimo._tracer import attach_trace_context, kernel_tracer
from marimo._types.ids import CellId_t, UIElementId, VariableName
from marimo._types.lifespan import Lifespan
from marimo._utils.asyncio_utils import run_coroutine_blocking
from marimo._utils.lifespans import Lifespans
from marimo._utils.paths import normalize_path
from marimo._utils.platform import is_pyodide
from marimo._utils.signals import restore_signals
from marimo._utils.typed_connection import TypedConnection

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence
    from types import ModuleType

    from marimo._plugins.ui._core.ui_element import UIElement
    from marimo._runtime.virtual_file import VirtualFileStorageType
    from marimo._save.loaders.loader import Loader

LOGGER = _loggers.marimo_logger()
_NOT_IMPORTED = object()

_KERNEL_LIFESPAN_REGISTRY = EntryPointRegistry[Lifespan[None]](
    "marimo.kernel.lifespan",
)


@mddoc
def defs() -> tuple[str, ...]:
    """Get the definitions of the currently executing cell.

    Returns:
        tuple[str, ...]: A tuple of the currently executing cell's defs.
    """
    try:
        ctx = get_context()
    except ContextNotInitializedError:
        return ()

    if ctx.execution_context is not None:
        cell_id = ctx.execution_context.cell_id
        # The scratchpad cell lives in a Runner-local graph, not in
        # ctx.graph (which always returns the kernel's main graph). It
        # also has no meaningful defs in any case.
        if cell_id not in ctx.graph.cells:
            return ()
        return tuple(sorted(defn for defn in ctx.graph.cells[cell_id].defs))
    return ()


@mddoc
def refs() -> tuple[str, ...]:
    """Get the references of the currently executing cell.

    Returns:
        tuple[str, ...]: A tuple of the currently executing cell's refs.
    """
    try:
        ctx = get_context()
    except ContextNotInitializedError:
        return ()

    # builtins that have not been shadowed by the user
    unshadowed_builtins = BUILTINS.difference(
        set(ctx.graph.definitions.keys())
    )

    if ctx.execution_context is not None:
        cell_id = ctx.execution_context.cell_id
        # Scratchpad cell isn't registered in the main graph; same as
        # defs() above.
        if cell_id not in ctx.graph.cells:
            return ()
        return tuple(
            sorted(
                defn
                for defn in ctx.graph.cells[cell_id].refs
                # exclude builtins that have not been shadowed
                if defn not in unshadowed_builtins
            )
        )
    return ()


@mddoc
def query_params() -> QueryParams:
    """Get the query parameters of a marimo app.

    Examples:
        Keep the text input in sync with the URL query parameters:

        ```python3
        # In its own cell
        query_params = mo.query_params()

        # In another cell
        search = mo.ui.text(
            value=query_params["search"] or "",
            on_change=lambda value: query_params.set("search", value),
        )
        search
        ```

        You can also set the query parameters reactively:

        ```python3
        toggle = mo.ui.switch(label="Toggle me")
        toggle

        # In another cell
        query_params["is_enabled"] = toggle.value
        ```

    Returns:
        QueryParams: A QueryParams object containing the query parameters.
            You can directly interact with this object like a dictionary.
            If you mutate this object, changes will be persisted to the frontend
            query parameters and any other cells referencing the query parameters
            will automatically re-run.
    """
    return get_context().query_params


@mddoc
def app_meta() -> AppMeta:
    """Get the metadata of a marimo app.

    The `AppMeta` class provides access to runtime metadata about a marimo app,
    such as its display theme and execution mode.

    Examples:
        Get the current theme and conditionally set a plotting library's theme:

        ```python
        import altair as alt

        # Enable dark theme for Altair when marimo is in dark mode
        alt.themes.enable(
            "dark" if mo.app_meta().theme == "dark" else "default"
        )
        ```

        Show content only in edit mode:

        ```python
        # Only show this content when editing the notebook
        mo.md("# Developer Notes") if mo.app_meta().mode == "edit" else None
        ```

        Get the current request headers or user info:

        ```python
        request = mo.app_meta().request
        print(request.headers)
        print(request.user)
        ```

    Returns:
        AppMeta: An AppMeta object containing the app's metadata.
    """
    return AppMeta()


@mddoc
def cli_args() -> CLIArgs:
    """Get the command line arguments of a marimo notebook.

    Examples:
        `marimo edit notebook.py -- -size 10`

        ```python3
        # Access the command line arguments
        size = mo.cli_args().get("size") or 100

        for i in range(size):
            print(i)
        ```

    Returns:
        CLIArgs: A dictionary containing the command line arguments.
            This dictionary is read-only and cannot be mutated.
    """
    return get_context().cli_args


@mddoc
def notebook_dir() -> pathlib.Path | None:
    """Get the directory of the currently executing notebook.

    Returns:
        pathlib.Path | None: A pathlib.Path object representing the directory of the current
            notebook, or None if the notebook's directory cannot be determined.

    Examples:
        ```python
        data_file = mo.notebook_dir() / "data" / "example.csv"
        # Use the directory to read a file
        if data_file.exists():
            print(f"Found data file: {data_file}")
        else:
            print("No data file found")
        ```
    """
    try:
        ctx = get_context()
    except ContextNotInitializedError:
        filename = NOTEBOOK_FILENAME.get()
        if filename is None:
            # Outside a notebook (e.g. exported to Jupyter), use the cwd.
            return pathlib.Path.cwd()
    else:
        # NB: __file__ is patched by runner, so always bound to be correct.
        filename = ctx.globals.get("__file__", None) or ctx.filename
    if filename is not None:
        path = normalize_path(pathlib.Path(filename))
        while not path.is_dir():
            path = path.parent
        return path

    return None


class URLPath(pathlib.PurePosixPath):
    """
    Wrapper around pathlib.Path that preserves the "://" in the URL protocol.
    """

    def __str__(self) -> str:
        return super().__str__().replace(":/", "://")


@mddoc
def notebook_location() -> pathlib.PurePath | None:
    """Get the location of the currently executing notebook.

    In WASM, this is the URL of webpage, for example, `https://my-site.com`.
    For nested paths, this is the URL including the origin and pathname.
    `https://<my-org>.github.io/<my-repo>/folder`.

    In non-WASM, this is the directory of the notebook, which is the same as
    `mo.notebook_dir()`.

    Examples:
        In order to access data both locally and when a notebook runs via
        WebAssembly (e.g. hosted on GitHub Pages), you can use this
        approach to fetch data from the notebook's location.

        ```python
        import polars as pl

        data_path = mo.notebook_location() / "public" / "data.csv"
        df = pl.read_csv(str(data_path))
        df.head()
        ```

    Returns:
        Path | None: A Path object representing the URL or directory of the current
            notebook, or None if the notebook's directory cannot be determined.
    """
    if is_pyodide():
        from js import location  # type: ignore

        path_location = pathlib.Path(str(location))
        # The location looks like https://marimo-team.github.io/marimo-gh-pages-template/notebooks/assets/worker-BxJ8HeOy.js
        # We want to crawl out of the assets/ folder
        if "assets" in path_location.parts:
            return URLPath(str(path_location.parent.parent))
        return URLPath(str(path_location))

    else:
        return notebook_dir()


@dataclasses.dataclass
class StartupCellCache:
    """Compilation results consumed once when startup cells enter the graph."""

    _entries: dict[CellId_t, tuple[str, CellImpl | None, Error | None]] = (
        dataclasses.field(default_factory=dict)
    )

    def __bool__(self) -> bool:
        return bool(self._entries)

    def store(
        self,
        cell_id: CellId_t,
        code: str,
        cell: CellImpl | None,
        error: Error | None,
    ) -> None:
        self._entries[cell_id] = (code, cell, error)

    def take(
        self, cell_id: CellId_t, code: str, carried_imports: list[ImportData]
    ) -> tuple[CellImpl | None, Error | None] | None:
        cached = self._entries.pop(cell_id, None)
        if cached is not None and cached[0] == code and not carried_imports:
            return cached[1], cached[2]
        return None

    def peek(self, cell_id: CellId_t, code: str) -> CellImpl | None:
        """The compiled cell for this source, left in the cache."""
        cached = self._entries.get(cell_id)
        if cached is not None and cached[0] == code:
            return cached[1]
        return None

    def invalidate(self, cell_id: CellId_t, code: str | None = None) -> None:
        """Discard a result unless it still matches the supplied source."""
        cached = self._entries.get(cell_id)
        if cached is not None and cached[0] != code:
            del self._entries[cell_id]

    def retain(self, cell_ids: Iterable[CellId_t]) -> None:
        for cell_id in self._entries.keys() - set(cell_ids):
            del self._entries[cell_id]

    def clear(self) -> None:
        self._entries.clear()


@dataclasses.dataclass
class CellMetadata:
    """CellMetadata class for storing cell metadata.

    Metadata the kernel needs to persist, even when a cell is removed
    from the graph or when a cell can't be formed from user code due to syntax
    errors.

    Attributes:
        config (CellConfig): Configuration for the cell.
    """

    config: CellConfig = dataclasses.field(default_factory=CellConfig)
    # Retain validated source even when a syntax error prevents registration.
    code: str | None = None
    code_fingerprint: str | None = None
    carried_cache_loaders: dict[Name, State[Loader]] = dataclasses.field(
        default_factory=dict
    )


@dataclasses.dataclass(frozen=True)
class Binding:
    """The execution that owns a notebook name and its value's revision."""

    cell_id: CellId_t
    execution_id: str
    revision: Revision
    imported: object = _NOT_IMPORTED
    sql: SQLBinding | None = None


def _in_memory_qualified_name(
    variable: VariableData,
    name: Name,
    attached_catalogs: Callable[[], set[str]],
) -> str | None:
    """Resolve the quoted, qualified name of an in-memory table/view.

    Returns `None` if the object doesn't live in the "memory" catalog.

    `attached_catalogs` lazily resolves DuckDB's attached catalogs; callers
    should memoize it when resolving many names, to avoid repeated queries.
    """
    sql_ref = variable.sql_ref
    catalog = sql_ref.catalog if sql_ref else None
    schema = sql_ref.schema if sql_ref else None

    if catalog is None and schema is not None:
        # A two-part name (e.g. `CREATE TABLE foo.bar ...`) is ambiguous:
        # `foo` could be a schema in the default "memory" catalog, or
        # shorthand for the catalog `foo` (i.e. `foo.main.bar`). Disambiguate
        # against DuckDB's actual attached catalogs, so we don't mistake an
        # attached database for a "memory" schema (or vice versa).
        if schema.lower() in attached_catalogs():
            catalog, schema = schema, "main"

    catalog = catalog or "memory"
    if catalog != "memory":
        return None
    schema = schema or "main"
    return quote_qualified_name(catalog, schema, name)


@contextlib.contextmanager
def _startup_imports(filename: str | None) -> Iterator[None]:
    """Hide inherited notebook paths while a kernel subprocess starts."""
    if not filename:
        yield
        return

    directory = pathlib.Path(filename).parent
    path_snapshot = sys.path.copy()
    visible = []
    for entry in path_snapshot:
        try:
            if isinstance(entry, str) and directory.samefile(
                entry or os.curdir
            ):
                continue
        except (OSError, ValueError):
            # sys.path can include missing paths and paths inside archives.
            pass
        visible.append(entry)

    sys.path[:] = visible
    try:
        yield
    finally:
        sys.path[:] = path_snapshot


class Kernel:
    """Kernel that manages the dependency graph and its execution.

    Args:
        cell_configs (dict[CellId_t, CellConfig]): Initial configuration for each cell.
        app_metadata (AppMetadata): Metadata about the notebook.
        user_config (MarimoConfig): The initial user configuration.
        streams (KernelStreams): The four I/O channels (stream, stdout, stderr, stdin).
        module (ModuleType): Module in which to execute code.
        enqueue_control_request (Callable[[ControlRequest], None]): Callback to enqueue control requests.
        debugger_override (marimo_pdb.MarimoPdb | None): A replacement for the built-in Pdb.
    """

    def __init__(
        self,
        *,
        cell_configs: dict[CellId_t, CellConfig],
        app_metadata: AppMetadata,
        user_config: MarimoConfig,
        streams: KernelStreams,
        module: ModuleType,
        enqueue_control_request: Callable[[CommandMessage], None],
        hooks: NotebookCellHooks,
        debugger_override: marimo_pdb.MarimoPdb | None = None,
        config_overrides: tuple[ConfigPath, ...] = (),
        defer_import_paths: bool = False,
    ) -> None:
        self.app_metadata = app_metadata
        self.query_params = QueryParams(app_metadata.query_params)
        self.cli_args = CLIArgs(app_metadata.cli_args)
        self.argv = (
            [app_metadata.filename or ""] + app_metadata.argv
            if app_metadata.argv is not None
            else sys.argv
        )

        # We update sys.argv to be [filename, args after '--'] so modules like
        # argparse, simple-parser work out of the box.
        #
        # TODO(akshayka): The notebook globals share modules with the kernel
        # process; if we ever isolate them, push this mutation down into the
        # kernel globals.
        sys.argv = self.argv

        self._streams = streams
        self.enqueue_control_request = enqueue_control_request
        # timestamp at which most recently processed interrupt was seen;
        # the kernel rejects run requests that were issued before that
        # timestamp, to save the user from having to spam the interrupt button
        self.last_interrupt_timestamp: float | None = None

        self.secrets_callbacks = SecretsCallbacks(self)
        self.datasets_callbacks = DatasetCallbacks(self)
        self.packages_callbacks = PackagesCallbacks(self)
        self.sql_callbacks = SqlCallbacks(self)
        self.cache_callbacks = CacheCallbacks(
            self,
            caching_enabled=lambda: cache_cells_enabled(self.user_config),
            notebook_filename=app_metadata.filename,
        )
        self.external_storage_callbacks = ExternalStorageCallbacks(self)
        self._callbacks: list[KernelCallback] = [
            self.secrets_callbacks,
            self.datasets_callbacks,
            self.sql_callbacks,
            self.cache_callbacks,
            self.external_storage_callbacks,
        ]

        self.agent_connections = AgentConnections()
        self.router = RequestRouter()
        KernelRequestHandlers(self).register(self.router)
        for cb in self._callbacks:
            cb.register(self.router)

        self._hooks = hooks.copy()
        self._hooks.add_post_execution(self._bind_variables)

        self._globals_lock = threading.RLock()
        self._state_lock = threading.RLock()
        self._bindings: dict[str, Binding] = {}
        self._out_of_band_worker_started = False

        self.debugger = debugger_override
        if self.debugger is not None:
            patches.patch_pdb(self.debugger)

        self._module = module
        self.graph = dataflow.DirectedGraph()
        self._last_variables_version: int | None = None
        self._last_variables: list[VariableDeclarationNotification] | None = (
            None
        )
        self.agent = Agent()
        self._instantiated = False
        # Source awaiting graph registration, from lazy startup or later edits.
        self._pending_execution_requests: dict[
            CellId_t, ExecuteCellCommand
        ] = {}
        self._startup_cell_cache = StartupCellCache()
        self.cell_metadata: dict[CellId_t, CellMetadata] = {
            cell_id: CellMetadata(config=config)
            for cell_id, config in cell_configs.items()
        }
        # Planned attempts not yet started, consumed by whichever run next
        # evaluates or skips the cell, so a nested command does not open a
        # second attempt for a cell the outer run has planned.
        self._planned: dict[CellId_t, ExecutionAttempt] = {}
        self.module_registry = ModuleRegistry(
            self.graph, excluded_modules=set()
        )
        self.autoreload_manager = AutoreloadManager(self)

        # Load runtime settings from user config
        self.user_config = user_config
        self.config_overrides = set(config_overrides)
        self.reactive_execution_mode: OnCellChangeType = (
            user_config.runtime.on_cell_change
        )
        self.execution_type: ExecutionType = (
            user_config.experimental.execution_type
        )
        self._update_runtime_from_user_config(user_config)

        # initializers to override construction of ui elements
        self.ui_initializers: dict[str, Any] = {}
        # errored cells
        self.errors: dict[CellId_t, tuple[Error, ...]] = {}
        # Mapping from state to the cell when its setter
        # was invoked. New state updates evict older ones.
        self.state_updates: dict[State[Any], CellId_t] = {}

        # Override getpass.getpass to route through marimo's stdin with
        # password masking, instead of trying /dev/tty or falling back
        # to plaintext with warnings.
        import getpass

        getpass.getpass = getpass_override
        # Route webbrowser.open() to an iframe in the cell output when the
        # browser cannot launch or the module is a stub (Pyodide).
        # Browser discovery runs on first use, never at startup.
        patches.patch_webbrowser()
        # micropip only patched in non-pyodide environments.
        if not is_pyodide():
            patches.patch_micropip()

        exec("import marimo as __marimo__", self.globals)

        # Lifespans
        lifespan = Lifespans(_KERNEL_LIFESPAN_REGISTRY.get_all())
        self._lifespan: contextlib.AbstractAsyncContextManager[None] | None = (
            None
        )
        if lifespan.has_lifespans():
            self._lifespan = lifespan(None)
        # A kernel can be torn down without ever being instantiated, and
        # exiting a lifespan that was never entered raises.
        self._lifespan_entered = False

        if not defer_import_paths:
            self.install_import_paths()

    def install_import_paths(self) -> None:
        """Make configured paths and local modules available to notebook code."""
        for path in self.user_config.runtime.pythonpath or ():
            if path not in sys.path:
                sys.path.insert(0, path)

        if self.app_metadata.filename is not None:
            # TODO(akshayka): When a file is renamed / moved to another folder,
            # we need to update sys.path.
            try:
                notebook_directory = str(
                    normalize_path(
                        pathlib.Path(self.app_metadata.filename).parent
                    )
                )
                if notebook_directory not in sys.path:
                    sys.path.insert(0, notebook_directory)
            except Exception as e:
                LOGGER.warning(
                    "Failed to add directory to path (error %e)", str(e)
                )
        elif "" not in sys.path:
            # an empty string represents ...
            #   the current directory, when using
            #      marimo edit filename.py / marimo run
            #   the marimo home directory, when using
            #      marimo edit (ie homepage)
            sys.path.insert(0, "")

    @property
    def stream(self) -> Stream:
        return self._streams.stream

    @property
    def stdout(self) -> Stdout | None:
        return self._streams.stdout

    @property
    def stderr(self) -> Stderr | None:
        return self._streams.stderr

    @property
    def stdin(self) -> Stdin | None:
        return self._streams.stdin

    def teardown_callbacks(self) -> None:
        """Run callback teardown while the runtime context is still alive."""
        for cb in self._callbacks:
            if isinstance(cb, SupportsTeardown):
                try:
                    cb.teardown()
                except Exception:
                    LOGGER.warning("Callback teardown failed", exc_info=True)

    def teardown(self) -> None:
        """Teardown resources owned by the kernel."""
        self._startup_cell_cache.clear()
        if self.stdout is not None:
            self.stdout._stop()
        if self.stderr is not None:
            self.stderr._stop()
        if self.stdin is not None:
            self.stdin._stop()
        self.stream.stop()

        self.autoreload_manager.teardown()

        # TODO(akshayka): There's a memory leak in run mode, with memory
        # usage increasing with each session creation. Somehow the kernel
        # globals appear to leak, even though the thread exits. As a hack we
        # manually clear kernel memory.
        self._module.__dict__.clear()

        # Teardown lifespans. NB. teardown can run inside an event loop,
        # where `asyncio.run` raises.
        if self._lifespan is not None and self._lifespan_entered:
            run_coroutine_blocking(self._lifespan.__aexit__(None, None, None))

    def lazy(self) -> bool:
        return self.reactive_execution_mode == "lazy"

    def _execute_stale_cells_callback(self) -> None:
        return self.enqueue_control_request(ExecuteStaleCellsCommand())

    def _update_runtime_from_user_config(self, config: MarimoConfig) -> None:
        package_manager = config.package_management.manager
        autoreload_mode = config.runtime.auto_reload
        self.reactive_execution_mode = config.runtime.on_cell_change
        self.user_config = config

        self.packages_callbacks.update_package_manager(package_manager)
        self.autoreload_manager.update_from_config(autoreload_mode)

    @property
    def globals(self) -> dict[Any, Any]:
        return self._module.__dict__

    @contextlib.contextmanager
    def lock_globals(self) -> Iterator[None]:
        # The only other thread accessing globals is the out-of-band worker.
        # If we haven't started one, there's no need to lock globals.
        if self._out_of_band_worker_started:
            with self._globals_lock:
                yield
        else:
            yield

    def start_out_of_band_worker(
        self, out_of_band_queue: QueueType[OutOfBandCommand]
    ) -> None:
        """Start the background worker for out-of-band commands.

        Drains the queue on its own thread so these commands apply even while
        a cell is executing (the control queue is blocked behind the running
        cell). Must be called after the context is initialized.
        """
        from marimo._runtime.kernel_lifecycle import collapse_out_of_band

        def _worker() -> None:
            while True:
                # Block for the next command, then drain and dispatch whatever
                # else is queued in one pass (latest of each type wins).
                commands = collapse_out_of_band(
                    out_of_band_queue, first=out_of_band_queue.get()
                )
                # Breakpoint updates are latency-sensitive; apply them before
                # the (potentially slow, docstring-resolving) completion
                # command queued in the same drain pass.
                commands.sort(
                    key=lambda c: (
                        0 if isinstance(c, SetBreakpointsCommand) else 1
                    )
                )
                for command in commands:
                    self.dispatch_out_of_band(command, docstrings_limit=80)

        threading.Thread(target=_worker, daemon=True).start()
        self._out_of_band_worker_started = True

    def dispatch_out_of_band(
        self, command: OutOfBandCommand, *, docstrings_limit: int
    ) -> None:
        """Apply a single out-of-band command.

        The one place that maps an `OutOfBandCommand` to its handler; extend
        with a new branch when adding a member to the union.
        """
        if isinstance(command, SetBreakpointsCommand):
            self.set_breakpoints(command)
        elif isinstance(command, CodeCompletionCommand):
            self.code_completion(command, docstrings_limit=docstrings_limit)
        else:
            # Exhaustiveness guard: a new OutOfBandCommand member without a
            # branch here would otherwise be silently dropped by the worker.
            assert_never(command)

    def set_breakpoints(self, request: SetBreakpointsCommand) -> None:
        """Update this runtime's debugger breakpoints.

        Replaces the full set; read by the frame watcher (`DebuggerLifecycle`).
        """
        if self.debugger is None:
            return
        self.debugger.breakpoints = {
            cell_id: set(lines)
            for cell_id, lines in request.breakpoints.items()
            if lines
        }

    @kernel_tracer.start_as_current_span("code_completion")
    def code_completion(
        self, request: CodeCompletionCommand, docstrings_limit: int
    ) -> None:
        from marimo._runtime.complete import complete

        complete(
            request,
            self.graph,
            self.globals,
            self._globals_lock,
            self.stream,
            docstrings_limit,
        )

    @contextlib.contextmanager
    def _install_execution_context(
        self, cell_id: CellId_t, setting_element_value: bool = False
    ) -> Iterator[ExecutionContext]:
        """NB: When installed, KeyboardInterrupts may be raised, which MUST be caught.

        try:
            with self._install_execution_context():
                # Keyboard interrupts may be raised!
                ...
        except KeyboardInterrupt:
            ...
        """
        ctx = get_context()
        assert isinstance(ctx, KernelRuntimeContext)
        ctx.execution_context = (
            exec_ctx := ExecutionContext(cell_id, setting_element_value)
        )
        with (
            get_context().provide_ui_ids(str(cell_id)),
            redirect_streams(
                cell_id,
                stream=self.stream,
                stdout=self.stdout,
                stderr=self.stderr,
                stdin=self.stdin,
            ),
            self.autoreload_manager.cell_scope(),
        ):
            try:
                yield exec_ctx
            finally:
                ctx.execution_context = None

    def _register_cell(
        self,
        cell_id: CellId_t,
        cell: CellImpl,
        stale: bool,
    ) -> None:
        if cell_id in self.cell_metadata:
            # If we already have a config for this cell id, restore it
            # This can happen when a cell was previously deactivated (due to a
            # syntax error or multiple definition error, for example) and then
            # re-registered
            cell.configure(self.cell_metadata[cell_id].config)
        elif cell_id not in self.cell_metadata:
            self.cell_metadata[cell_id] = CellMetadata()
        self.cell_metadata[cell_id].code = cell.code

        self.graph.register_cell(cell_id, cell)
        if stale:
            self.graph.cells[cell_id].set_stale(stale=True)
        # leaky abstraction: the graph doesn't know about stale modules, so
        # we have to check for them here.
        self.autoreload_manager.flag_if_imports_stale(cell)
        LOGGER.debug("registered cell %s", cell_id)
        LOGGER.debug("parents: %s", self.graph.parents[cell_id])
        LOGGER.debug("children: %s", self.graph.children[cell_id])

    def _compile_filename(self) -> str | None:
        # In run mode or debugpy, tracebacks reference the real notebook.
        if get_mode() == "run" or os.environ.get("DEBUGPY_RUNNING"):
            return self.app_metadata.filename
        return None

    def seed_startup_cells(self, cells: Iterable[CellImpl]) -> None:
        """Reuse cells compiled by the in-process notebook loader."""
        if self._compile_filename() is not None:
            return
        for cell in cells:
            self._startup_cell_cache.store(
                cell.cell_id, cell.code, cell.as_compiled(), None
            )

    def _try_compiling_cell(
        self, cell_id: CellId_t, code: str, carried_imports: list[ImportData]
    ) -> tuple[CellImpl | None, Error | None]:
        cached = self._startup_cell_cache.take(cell_id, code, carried_imports)
        if cached is not None:
            return cached

        error: Error | None = None
        try:
            cell = compile_cell(
                code,
                cell_id=cell_id,
                carried_imports=carried_imports,
                filename=self._compile_filename(),
            )
        except Exception as e:
            cell = None
            if isinstance(e, SyntaxError):
                tmpio = io.StringIO()
                traceback.print_exc(file=tmpio, limit=0)
                tmpio.seek(0)
                syntax_error = tmpio.read().split("\n")
                # first line has the form File XXX, line XXX
                syntax_error[0] = syntax_error[0][
                    syntax_error[0].find("line") :
                ]

                lineno = getattr(e, "lineno", None)
                if isinstance(e, ImportStarError):
                    error = MarimoImportStarError(msg=str(e), lineno=lineno)
                elif isinstance(e, LazyImportError):
                    # NB. str(e) appends the line number already in lineno.
                    error = MarimoLazyImportError(msg=e.msg, lineno=lineno)
                else:

                    def _get_syntax_hints(broken_line: str) -> str:
                        if broken_line.startswith("!"):
                            if "pip" in broken_line:
                                return "\nTo install packages, use the package manager panel."
                            return "\nTo run shell commands, use os.subprocess(...)"
                        elif broken_line.startswith("%"):
                            return (
                                "\nIPython magic commands (starting with %) are not supported."
                                "\nSee: https://links.marimo.app/from-jupyter-magics"
                            )
                        return ""

                    hint = ""
                    if len(syntax_error) > 1:
                        hint = _get_syntax_hints(syntax_error[1].strip())
                    error = MarimoSyntaxError(
                        msg="\n".join(syntax_error) + hint, lineno=lineno
                    )
            else:
                tmpio = io.StringIO()
                traceback.print_exc(file=tmpio)
                tmpio.seek(0)
                error = UnknownError(msg=tmpio.read())
        return cell, error

    def _try_registering_cell(
        self,
        cell_id: CellId_t,
        code: str,
        carried_imports: list[ImportData],
        stale: bool,
    ) -> Error | None:
        """Attempt to register a cell with given id and code.

        Precondition: a cell with the supplied id must not already exist in the
        graph.

        If cell was unable to be registered, returns an Error object.
        """
        cell, error = self._try_compiling_cell(cell_id, code, carried_imports)

        if cell is not None:
            self._register_cell(cell_id, cell, stale)

        return error

    def _maybe_register_cell(
        self, cell_id: CellId_t, code: str, stale: bool
    ) -> tuple[set[CellId_t], Error | None]:
        """Register a cell (given by id, code) if not already registered.

        If a cell with id `cell_id` is already registered but with different
        code, that cell is deleted from the graph and a new cell with the
        same id but different code is registered.

        Returns:
        - a set of ids for cells that were previously children of `cell_id`
          but are no longer children of `cell_id` after registration;
          only non-empty when `cell-id` was already registered but with
          different code.
        - an `Error` if the cell couldn't be registered, `None` otherwise
        """
        previous_children: set[CellId_t] = set()
        error = None
        if not self.graph.is_cell_cached(cell_id, code):
            previous_cell = self.graph.cells.get(cell_id, None)

            if (
                previous_cell is not None
                and previous_cell.import_workspace.is_import_block
            ):
                # If the previous is being replaced by another import block,
                # then the new cell should try to carry over the previous
                # cell's imports to prevent unnecessary re-runs.
                carried_imports = [
                    import_data
                    for import_data in previous_cell.imports
                    if import_data.definition in self.globals
                    and import_data.definition
                    in previous_cell.import_workspace.imported_defs
                ]
            else:
                carried_imports = []

            with self._state_lock:
                carried_values = (
                    self._imported_values(previous_cell)
                    if previous_cell is not None and carried_imports
                    else {}
                )
                if previous_cell is not None:
                    LOGGER.debug("Deleting cell %s", cell_id)
                    previous_children = self._deactivate_cell(cell_id)

            error = self._try_registering_cell(
                cell_id, code, carried_imports=carried_imports, stale=stale
            )
            if error is None:
                new_cell = self.graph.cells[cell_id]
                workspace = new_cell.import_workspace
                workspace.carried_values = {
                    name: carried_values[name]
                    for name in workspace.imported_defs
                    if name in carried_values
                }
                metadata = self.cell_metadata[cell_id]
                metadata.carried_cache_loaders = {
                    name: state
                    for name, state in metadata.carried_cache_loaders.items()
                    if name in new_cell.defs or name in new_cell.temporaries
                }
            if error is not None and previous_cell is not None:
                # A registration error keeps the previous cell in the graph,
                # and it is no longer stale.
                previous_cell.set_stale(False)

        LOGGER.debug(
            "graph:\n\tcell id %s\n\tparents %s\n\tchildren %s",
            cell_id,
            self.graph.parents,
            self.graph.children,
        )

        # We only return cells that were previously children of cell_id
        # but are no longer children of the newly registered cell; these
        # returned cells are stale.
        children = self.graph.children.get(cell_id, set())
        return previous_children - children, error

    def _delete_variables(
        self,
        variables: dict[Name, list[VariableData]],
        exclude_defs: set[Name],
    ) -> None:
        """Delete `names` from kernel, except for `exclude_defs`"""
        # Memoize the attached-catalog lookup
        attached_catalogs: set[str] | None = None

        def get_attached_catalogs() -> set[str]:
            nonlocal attached_catalogs
            if attached_catalogs is None:
                attached_catalogs = {
                    catalog.name for catalog in get_attached_duckdb_catalogs()
                }
            return attached_catalogs

        with self._state_lock:
            for name, variable_data in variables.items():
                # Take the last definition of the variable
                variable = variable_data[-1]
                if name in exclude_defs:
                    continue

                binding_name = (
                    variable.sql_ref.qualified_name
                    if variable.sql_ref is not None
                    else name
                )
                self._bindings.pop(binding_name, None)

                if variable.kind == "table" and DependencyManager.duckdb.has():
                    import duckdb

                    # We only drop in-memory tables: we don't want to drop tables
                    # on databases!
                    qualified = _in_memory_qualified_name(
                        variable, name, get_attached_catalogs
                    )
                    if qualified is not None:
                        try:
                            duckdb.execute(f"DROP TABLE IF EXISTS {qualified}")
                        except Exception as e:
                            LOGGER.warning(
                                "Failed to drop table %s: %s", name, e
                            )
                elif (
                    variable.kind == "view" and DependencyManager.duckdb.has()
                ):
                    import duckdb

                    # We only drop in-memory views for the same reason.
                    qualified = _in_memory_qualified_name(
                        variable, name, get_attached_catalogs
                    )
                    if qualified is not None:
                        try:
                            duckdb.execute(f"DROP VIEW IF EXISTS {qualified}")
                        except Exception as e:
                            LOGGER.warning(
                                "Failed to drop view %s: %s", name, e
                            )
                elif (
                    variable.kind == "catalog"
                    and DependencyManager.duckdb.has()
                ):
                    import duckdb

                    try:
                        identifier = quote_sql_identifier(
                            variable.catalog_name or name
                        )
                        duckdb.execute(
                            f"DETACH DATABASE IF EXISTS {identifier}"
                        )
                    except Exception as e:
                        LOGGER.warning(
                            "Failed to detach catalog %s: %s", name, e
                        )
                else:
                    if name in self.globals:
                        del self.globals[name]

                    # Restore module-level __doc__ so it doesn't fall
                    # through to builtins.__doc__
                    if name == "__doc__":
                        self.globals["__doc__"] = (
                            self.app_metadata.docstring
                            or "Created for the marimo kernel."
                        )

                    if (
                        "__annotations__" in self.globals
                        and name in self.globals["__annotations__"]
                    ):
                        del self.globals["__annotations__"][name]

    def _invalidate_cell_state(
        self,
        cell_id: CellId_t,
        exclude_defs: set[Name] | None = None,
        *,
        deletion: bool = False,
    ) -> None:
        """Cleanup state associated with this cell.

        Deletes a cell's defs from the kernel state, except for the names in
        `exclude_defs`, and instructs the frontend to invalidate its UI
        elements.
        """
        cell = self.graph.cells[cell_id]
        cell.import_workspace.imported_defs = set()
        cell.import_workspace.carried_values.clear()

        temporaries = {
            name: [VariableData(kind="variable")] for name in cell.temporaries
        }
        variables = {**cell.variable_data, **temporaries}
        exclude_defs = exclude_defs if exclude_defs is not None else set()
        ctx = get_context()
        if metadata := self.cell_metadata.get(cell_id):
            # Removing a cached function drops its reference to the loader.
            # Keep the loader alive until the cell can recreate the function.
            for name in variables:
                if name in exclude_defs:
                    continue
                state: State[Loader] | None = ctx.state_registry.lookup(
                    name, CACHE_LOADER_STATE_CONTEXT
                )
                if state is not None:
                    metadata.carried_cache_loaders[name] = state
        self._delete_variables(variables, exclude_defs)

        cell.set_output(None)
        if ctx.ui_element_registry.models is not None:
            ctx.ui_element_registry.models.invalidate(cell_id)
        ctx.cell_lifecycle_registry.dispose(cell_id, deletion=deletion)
        if deletion:
            # Traverse before the cell and its outgoing edges disappear.
            self._dispose_descendants({cell_id}, deletion=True)
        # Also clears frontend virtual files and cached widget values.
        broadcast_notification(RemoveUIElementsNotification(cell_id=cell_id))

    def _dispose_descendants(
        self, invalidated: set[CellId_t], *, deletion: bool = False
    ) -> None:
        # The roots already disposed their own items during invalidation.
        registry = get_context().cell_lifecycle_registry
        for cid in dataflow.transitive_closure(
            self.graph, invalidated, inclusive=False
        ):
            registry.dispose(cid, deletion=deletion)

    def _deactivate_cell(self, cell_id: CellId_t) -> set[CellId_t]:
        """Deactivate: remove from graph, invalidate state, but keep metadata

        Keeps the cell's config, in case we see the same cell again.

        In contrast to deleting a cell, which fully scrubs the cell
        from the kernel and graph.
        """
        self.autoreload_manager.forget_cell(cell_id)
        if cell_id not in self.errors:
            self._invalidate_cell_state(cell_id, deletion=True)
            return self.graph.delete_cell(cell_id)
        else:
            # An errored cell can be thought of as a cell that's in the graph
            # but that has no state in the kernel (because it was never run).
            # Its defs may overlap with defs of a non-errored cell, so we MUST
            # NOT delete/cleanup its defs from the kernel (i.e., an errored
            # cell shouldn't invalidate state of another cell).
            self.graph.delete_cell(cell_id)
            return set()

    def _delete_cell(self, cell_id: CellId_t) -> set[CellId_t]:
        """Delete a cell from the kernel and the graph.

        Deletion from the kernel involves removing cell's defs and
        de-registering its UI Elements.

        Deletion from graph is forwarded to graph object.
        """
        del self.cell_metadata[cell_id]
        cell = self.graph.cells[cell_id]
        cell.import_workspace.imported_defs = set()

        # Note: we don't remove packages from the inline script-metadata.

        return self._deactivate_cell(cell_id)

    def mutate_graph(
        self,
        execution_requests: Sequence[ExecuteCellCommand],
        deletion_requests: Sequence[DeleteCellCommand],
        cells_starting_stale: set[CellId_t] | None = None,
    ) -> set[CellId_t]:
        """Add and remove cells to/from the graph.

        This method adds the cells in `execution_requests` to the kernel's
        graph (deleting old versions of these cells, if any), and removes the
        cells in `deletion_requests` from the kernel's graph.

        The mutations that this method makes to the graph renders the
        kernel inconsistent (stale).

        This method does not register errors for cells that were previously
        valid and are not descendants of any of the newly registered cells.
        This is important for multiple definition errors, since a user may
        absent-mindedly redefine an existing name when creating a new cell:
        such a mistake shouldn't invalidate the program state.

        Returns:
        - set of cells that must be run to return kernel to consistent state
        """
        from marimo._lint.validate_graph import check_for_errors

        LOGGER.debug("Mutating graph.")
        LOGGER.debug("Current set of errors: %s", self.errors)
        # Invalidate the cached notebook→source position map so that
        # recompiled cells pick up the current file contents. This
        # matters for debugpy (edit mode) and `marimo run --watch`
        # where cells are recompiled after the file changes on disk.
        _build_source_position_map.cache_clear()
        cells_before_mutation = set(self.graph.cells.keys())
        cells_with_errors_before_mutation = set(self.errors.keys())
        cells_starting_stale = (
            set() if cells_starting_stale is None else cells_starting_stale
        )

        # The set of cells that were successfully registered
        registered_cell_ids: set[CellId_t] = set()

        # The set of cells that need to be re-run due to cells being
        # deleted/re-registered.
        cells_that_were_children_of_mutated_cells: set[CellId_t] = set()

        # Cells that were unable to be added to the graph due to syntax errors
        syntax_errors: dict[CellId_t, Error] = {}

        missing_modules_before_mutation = (
            self.module_registry.missing_modules()
        )

        # Newly imported namespaces, in registration order, to add to the
        # script metadata once for the whole batch: each update can spawn a
        # package-listing subprocess.
        #
        # TODO(akshayka): Consider using the module watcher to discover
        # packages used by a notebook; that would have the benefit of
        # discovering transitive dependencies, ie if a notebook used a
        # local module that in turn used packages available on PyPI.
        update_script_metadata = (
            self.packages_callbacks.should_update_script_metadata()
        )
        namespaces_to_add: dict[Name, None] = {}

        # Register and delete cells
        for er in execution_requests:
            # Edit-only batches must also retire source that a later run
            # could otherwise replay from the pending source.
            pending = self._pending_execution_requests.pop(er.cell_id, None)
            metadata = self.cell_metadata.setdefault(
                er.cell_id, CellMetadata()
            )
            previous_cell = (
                self.graph.cells.get(er.cell_id)
                if update_script_metadata
                else None
            )
            old_children, error = self._maybe_register_cell(
                er.cell_id,
                er.code,
                stale=er.cell_id in cells_starting_stale
                or pending is not None,
            )
            metadata.code = er.code
            metadata.code_fingerprint = er.code_fingerprint
            cells_that_were_children_of_mutated_cells |= old_children
            if error is None:
                registered_cell_ids.add(er.cell_id)
            else:
                syntax_errors[er.cell_id] = error
            if (
                update_script_metadata
                and (cell := self.graph.cells.get(er.cell_id)) is not None
                and cell is not previous_cell
            ):
                prev_imports = (
                    previous_cell.imported_namespaces
                    if previous_cell is not None
                    else set()
                )
                namespaces_to_add.update(
                    dict.fromkeys(cell.imported_namespaces - prev_imports)
                )

        # `from . import ...` contributes an empty namespace.
        namespaces_to_add.pop("", None)
        if namespaces_to_add:
            self.packages_callbacks.update_script_metadata(
                import_namespaces_to_add=list(namespaces_to_add)
            )

        for dr in deletion_requests:
            self._pending_execution_requests.pop(dr.cell_id, None)
            self._startup_cell_cache.invalidate(dr.cell_id)
            if dr.cell_id not in cells_before_mutation:
                self.cell_metadata.pop(dr.cell_id, None)
                continue
            cells_that_were_children_of_mutated_cells |= self._delete_cell(
                dr.cell_id
            )
        cells_in_graph = set(self.graph.cells.keys())

        # Removing or replacing a cell can shrink the set of missing packages.
        if missing_modules_before_mutation:
            missing_modules_after_mutation = (
                missing_modules_before_mutation
                & self.module_registry.modules()
            )
            if (
                missing_modules_after_mutation
                != missing_modules_before_mutation
            ):
                self.packages_callbacks.send_missing_packages_alert(
                    missing_modules_after_mutation
                )

        # Check for semantic errors, like multiple definition errors, cycle
        # errors, and delete nonlocal errors.
        semantic_errors = check_for_errors(self.graph)
        LOGGER.debug("After mutation, syntax errors %s", syntax_errors)
        LOGGER.debug("Semantic errors %s", semantic_errors)

        # Prune semantic errors: we won't invalidate cells that were previously
        # valid, except for cells we just tried to register
        #
        # We don't want "action at a distance": running
        # a cell shouldn't invalidate cells that were previously valid
        # and weren't requested for execution
        previously_valid_cell_ids = (
            cells_in_graph
            # cells successfully registered
            - registered_cell_ids
            # cells that already had errors
            - cells_with_errors_before_mutation
        )

        # defs that we shouldn't remove from the graph
        keep_alive_defs: set[Name] = set()
        for cid in list(semantic_errors.keys()):
            # If a cell was previously valid, don't invalidate it unless
            # we have to, ie, unless it is a descendant of a just-registered
            # cell that has an error
            #
            # Handles the introduction of a multiple definition error, eg
            #
            # cell 1: x = 0
            # cell 2 (requested for execution): x = 1
            #
            # cell 1 won't be invalidated because cell 1 was previously valid
            # and there's no path from cell 2 to cell 1
            if cid in previously_valid_cell_ids and not any(
                self.graph.get_path(other_cid, cid)
                for other_cid in registered_cell_ids
            ):
                del semantic_errors[cid]
                keep_alive_defs |= self.graph.cells[cid].defs

        all_errors = {**semantic_errors}
        for cid, error in syntax_errors.items():
            # No chance of collision because cells with syntax errors are not
            # in the graph, so can't be in semantic errors
            assert cid not in all_errors
            all_errors[cid] = (error,)

        LOGGER.debug(
            "Final set of errors, after pruning valid cells: %s", all_errors
        )
        cells_with_errors_after_mutation = set(all_errors.keys())

        # Construct sets of cells that will need to be re-run.

        # Cells that previously had errors (eg, multiple definition or cycle)
        # that no longer have errors need to be refreshed.
        cells_that_no_longer_have_errors = (
            cells_with_errors_before_mutation
            - cells_with_errors_after_mutation
        ) & cells_in_graph

        if self.reactive_execution_mode == "autorun":
            for cid in cells_that_no_longer_have_errors:
                # clear error outputs before running
                CellNotificationUtils.broadcast_output(
                    channel=CellChannel.OUTPUT,
                    mimetype="text/plain",
                    data="",
                    cell_id=cid,
                    status=None,
                )

        # Cells that were successfully registered need to be run
        cells_registered_without_error = (
            registered_cell_ids - cells_with_errors_after_mutation
        )

        # Cells that didn't have errors associated with them before the
        # run request but now have errors; these cells' descendants
        # will need to be run. Handles the case where a cell was cached (cell's
        # code didn't change), so its previous children were not added to
        # cells_that_were_children_of_mutated_cells
        cells_transitioned_to_error = (
            cells_with_errors_after_mutation
            - cells_with_errors_before_mutation
        ) & cells_before_mutation

        # Invalidate state defined by error-ed cells, with the exception of
        # names that were defined by valid cells (relevant for multiple
        # definition errors)
        errored_cells = [cid for cid in all_errors if cid in self.graph.cells]
        # Finalizers and dispose hooks can join threads that need _state_lock.
        for cid in errored_cells:
            self.graph.cells[cid].set_run_result_status("marimo-error")
            self._invalidate_cell_state(cid, exclude_defs=keep_alive_defs)
        if errored_cells:
            self._dispose_descendants(set(errored_cells))

        self.errors = all_errors
        for cid in self.errors:
            cell = self.graph.cells.get(cid, None)
            if (
                cell is not None
                and not cell.config.disabled
                and self.graph.is_disabled(cid)
            ):
                # this may be the first time we're seeing the cell: set its
                # status
                cell.set_runtime_state("disabled-transitively")

            # The error is up-to-date, since we just processed the graph
            if cell is not None:
                cell.set_stale(False)

            execution = self._plan_execution(cid, self._planned.pop(cid, None))
            with execution.activate():
                CellNotificationUtils.broadcast_error(
                    data=self.errors[cid],
                    clear_console=True,
                    cell_id=cid,
                    code=self.cell_metadata[cid].code,
                )
            execution.finish()

        self._broadcast_variables_if_changed()

        stale_cells = (
            set(
                itertools.chain(
                    cells_that_were_children_of_mutated_cells,
                    set().union(
                        *[
                            self.graph.children[cid]
                            for cid in cells_transitioned_to_error
                            if cid in self.graph.children
                        ]
                    )
                    - cells_with_errors_after_mutation,
                    cells_that_no_longer_have_errors,
                )
            )
            - cells_registered_without_error
        ) & cells_in_graph

        # If there is a setup cell and it is currently stale
        if setup_cell := self.graph.cells.get(CellId_t(SETUP_CELL_NAME)):
            # - then add it to the set of cells to run.
            # This makes the setup cell like a "root" cell to everything.
            if setup_cell.stale:
                cells_registered_without_error.add(setup_cell.cell_id)
        if self.reactive_execution_mode == "lazy":
            self.graph.set_stale(stale_cells, prune_imports=True)
            return cells_registered_without_error
        else:
            return cells_registered_without_error.union(stale_cells)

    def _broadcast_variables_if_changed(self) -> None:
        # The session uses kernel declarations to prune its runtime resources.
        version = self.graph.topology.node_version
        if (
            version == self._last_variables_version
            or get_context().is_embedded()
        ):
            return
        variables = self._variable_declarations()
        if variables != self._last_variables:
            broadcast_notification(VariablesNotification(variables=variables))
            self._last_variables = variables
        self._last_variables_version = version

    def _variable_declarations(self) -> list[VariableDeclarationNotification]:
        declarations = {
            name: VariableDeclarationNotification(
                name=VariableName(name),
                declared_by=sorted(declared_by),
                used_by=[],
            )
            for name, declared_by in sorted(self.graph.definitions.items())
        }
        for cid in sorted(self.graph.cells):
            for name in self.graph.cells[cid].refs:
                if name in declarations:
                    declarations[name].used_by.append(cid)
        return list(declarations.values())

    async def _run_cells(
        self,
        cell_ids: set[CellId_t],
        disabled_cells: frozenset[CellId_t] | None = None,
    ) -> None:
        """Run cells and any state updates they trigger"""

        with run_id_context(RUN_ID_CTX.get(None)):
            # This patch is an attempt to mitigate problems caused by the fact
            # that in run mode, kernels run in threads and share the same
            # sys.modules. Races can still happen, but this should help in most
            # common cases. We could also be more aggressive and run this before
            # every cell, or even before pickle.dump/pickle.dumps()
            with patches.patch_main_module_context(self._module):
                # Snapshot disabled cells that are in an error/cancelled state
                # BEFORE running, so we can clear them after the run if their
                # ancestor recovered.
                if disabled_cells is None:
                    disabled_cells = self.graph.disabled_cells()
                pre_run_errored_disabled = {
                    cid
                    for cid in disabled_cells
                    if self.graph.cells[cid].run_result_status
                    in ("exception", "marimo-error", "cancelled")
                }
                while cell_ids := await self._run_cells_internal(
                    cell_ids, disabled_cells
                ):
                    LOGGER.debug("Running state updates ...")
                    if self.lazy() and cell_ids:
                        self.graph.set_stale(cell_ids, prune_imports=True)
                        break
                    disabled_cells = self.graph.disabled_cells()
                LOGGER.debug("Finished run.")
                # Clear stale error state from disabled cells whose ancestor
                # recovered. Uses pre-run snapshot since run_result_status is
                # updated during the run.
                for cid in pre_run_errored_disabled:
                    cell_impl = self.graph.cells[cid]
                    if not self.graph.is_any_ancestor_errored(cid):
                        cell_impl.set_run_result_status("disabled")
                        status = cast(
                            RuntimeStateType,
                            "idle"
                            if cell_impl.config.disabled
                            else "disabled-transitively",
                        )
                        cell_impl.set_runtime_state(status)
                        CellNotificationUtils.broadcast_empty_output(
                            cell_id=cid, status=status
                        )

    async def maybe_autorun_cells(self, cell_ids: set[CellId_t]) -> None:
        if self.reactive_execution_mode == "autorun":
            await self._run_cells(cell_ids)
        else:
            # We prune imports so that only cells depending on unimported
            # modules are marked as stale
            self.graph.set_stale(cell_ids, prune_imports=True)

    def _read_inputs(
        self, cell: CellImpl
    ) -> dict[str, Revision | None] | None:
        if get_context().is_embedded() or get_mode() != "edit":
            return None
        with self._state_lock:
            sql_bindings = (
                [
                    binding.sql
                    for binding in self._bindings.values()
                    if binding.sql is not None
                ]
                if cell.sql_refs
                else []
            )
        existing_sql = set(existing_sql_bindings(sql_bindings))
        catalogs = frozenset(
            b.name for b in existing_sql if b.kind == "catalog"
        )
        with self._state_lock:
            inputs: dict[str, Revision | None] = {}
            for name in sorted(cell.refs):
                sql_ref = cell.sql_refs.get(name)
                matches = (
                    {
                        bound_name: binding
                        for bound_name, binding in self._bindings.items()
                        if binding.sql is not None
                        and binding.sql in existing_sql
                        and binding.sql.matches(sql_ref, catalogs)
                    }
                    if sql_ref is not None
                    else {}
                )
                inputs.update(
                    (name, binding.revision)
                    for name, binding in matches.items()
                )
                if not any(
                    binding.sql is not None
                    and binding.sql.kind in ("table", "view")
                    for binding in matches.values()
                ):
                    binding = self._bindings.get(name)
                    inputs[name] = (
                        binding.revision
                        if binding is not None
                        and binding.sql is None
                        and name in self.globals
                        else None
                    )
            return inputs

    def _imported_values(self, cell: CellImpl) -> dict[str, ImportedValue]:
        with self._state_lock:
            return {
                name: ImportedValue(binding.imported, binding.revision)
                for name in cell.import_workspace.imported_defs
                if name in self.globals
                and (binding := self._bindings.get(name)) is not None
                and binding.cell_id == cell.cell_id
                and binding.imported is not _NOT_IMPORTED
            }

    def _bind_variables(
        self,
        cell: CellImpl,
        ctx: hook_context.PostExecutionHookContext,
        result: cell_runner.RunResult,
    ) -> None:
        del result
        carried = cell.import_workspace.carried_values
        cell.import_workspace.carried_values = {}
        if not ctx.should_broadcast_data:
            return
        current = EXECUTION_CTX.get()
        assert current is not None
        sql_bindings = get_sql_bindings(cell)
        python_names = {
            name
            for name in cell.defs
            if cell.variable_data[name][-1].language == "python"
        }
        with self._state_lock:
            # A nested run may have produced a newer import while this cell
            # was queued. Its live binding takes precedence over the carry.
            previous_imports = carried | self._imported_values(cell)
            imports = (
                {item.definition for item in cell.imports}
                if cell.import_workspace.is_import_block
                else set()
            )
            self._unbind_variables(cell.deleted_refs - self.globals.keys())
            for name in python_names.intersection(self.globals):
                value = self.globals[name]
                previous = (
                    previous_imports.get(name) if name in imports else None
                )
                revision = (
                    previous.revision
                    if previous is not None and previous.value is value
                    else Revision(ExecutionId(current.id), 0)
                )
                self._bindings[name] = Binding(
                    cell.cell_id,
                    current.id,
                    revision,
                    value if name in imports else _NOT_IMPORTED,
                )
            for sql_binding in sql_bindings:
                self._bindings[sql_binding.name] = Binding(
                    cell.cell_id,
                    current.id,
                    Revision(ExecutionId(current.id), 0),
                    sql=sql_binding,
                )
            previews = self._publish_bindings(
                python_names | {binding.name for binding in sql_bindings}
            )
        self._publish_variable_previews(previews)

    def _unbind_variables(self, names: Iterable[str]) -> None:
        # Called under _state_lock, like _publish_bindings.
        removed = [
            VariableRemoval(name=name, execution_id=binding.execution_id)
            for name in sorted(names)
            if (binding := self._bindings.pop(name, None)) is not None
        ]
        if removed:
            broadcast_notification(
                VariableValuesNotification(variables=[], removed=removed),
                self.stream,
            )

    def _publish_bindings(
        self, names: Iterable[str], exempt_cell: CellId_t | None = None
    ) -> dict[str, tuple[object, Binding | None]]:
        # Called under _state_lock: readers must not see an unpublished revision.
        previews = {
            name: (self.globals.get(name), self._bindings.get(name))
            for name in sorted(names)
        }
        values = [
            VariableValue(
                name=name,
                value=None,
                datatype=binding.sql.kind if binding.sql else None,
                execution_id=binding.execution_id,
                revision=binding.revision,
            )
            for name, (_, binding) in previews.items()
            if binding is not None
        ]
        if values:
            broadcast_notification(
                VariableValuesNotification(
                    variables=values, exempt_cell=exempt_cell
                ),
                self.stream,
            )
        return previews

    def _publish_variable_previews(
        self, previews: dict[str, tuple[object, Binding | None]]
    ) -> None:
        # Formatting can run user code, including waiting for a state setter
        # on another thread. Never hold the state lock while rendering.
        values = {
            name: create_variable_value(name, value)
            for name, (value, binding) in previews.items()
            if binding is None or binding.sql is None
        }
        with self._state_lock:
            current = []
            for name, value in values.items():
                obj, binding = previews[name]
                if (
                    self._bindings.get(name) is not binding
                    or self.globals.get(name) is not obj
                ):
                    continue
                if binding is not None:
                    value.execution_id = binding.execution_id
                    value.revision = binding.revision
                current.append(value)
            if current:
                broadcast_notification(
                    VariableValuesNotification(variables=current), self.stream
                )

    def _update_variables(
        self, names: Iterable[str], exempt_cell: CellId_t | None = None
    ) -> None:
        """Advance the revision of each name's value.

        An update outdates every result that read the value. `exempt_cell`
        names the one cell it must not outdate, which is the cell whose own
        code made the update when the runtime will not run it again for it.
        """
        if get_context().is_embedded() or get_mode() != "edit":
            return
        with self._state_lock:
            revisions = {}
            for name in sorted(set(names)):
                if (
                    name not in self.globals
                    or (binding := self._bindings.get(name)) is None
                ):
                    continue
                revision = Revision(
                    binding.revision.execution_id, binding.revision.update + 1
                )
                self._bindings[name] = dataclasses.replace(
                    binding, revision=revision
                )
                revisions[name] = revision
            previews = self._publish_bindings(revisions, exempt_cell)
            current = EXECUTION_CTX.get()
            attempt = current.attempt if current is not None else None
            if exempt_cell is not None and attempt is not None:
                attempt.advance_inputs(revisions)
        self._publish_variable_previews(previews)

    @cached_property
    def _executor(self) -> Executor:
        # Plugin discovery scans installed distributions; scope it to the kernel.
        return resolve_executor()

    def _propagate_kernel_errors(
        self,
        ctx: hook_context.OnFinishHookContext,
    ) -> None:
        for cell_id, error in ctx.exceptions.items():
            if isinstance(error, MarimoStrictExecutionError):
                self.errors[cell_id] = (error,)

    async def _run_cells_internal(
        self, roots: set[CellId_t], disabled_cells: frozenset[CellId_t]
    ) -> set[CellId_t]:
        """Run cells, send outputs to frontends

        Returns set of cells that need to be re-run due to state updates.
        """

        # Some hooks are leaky and require the kernel
        # Free cell state ahead of running to relieve memory pressure
        #
        # NB: lazy kernels don't invalidate state of cancelled cells
        # descendants (cancelled == cells that raise exceptions), whereas
        # eager kernels do (since we clear all state ahead of time, and
        # have the closure of the roots in cells to run)
        workspaces: list[ImportWorkspace] = []

        def invalidate_state(ctx: hook_context.PreparationHookContext) -> None:
            for cid in ctx.cells_to_run:
                with self._state_lock:
                    cell = self.graph.cells[cid]
                    workspace = cell.import_workspace
                    workspaces.append(workspace)
                    carried = (
                        self._imported_values(cell) or workspace.carried_values
                    )
                    workspace.carried_values = {}
                    self._invalidate_cell_state(cid)
                    workspace.carried_values = carried
            with self._state_lock:
                self._dispose_descendants(set(ctx.cells_to_run))

        def finish_cell_execution(
            cell_impl: CellImpl,
            ctx: hook_context.PostExecutionHookContext,
            run_result: cell_runner.RunResult,
        ) -> None:
            del ctx
            if metadata := self.cell_metadata.get(cell_impl.cell_id):
                metadata.carried_cache_loaders.clear()
            if isinstance(run_result.exception, MarimoInterrupt):
                self.last_interrupt_timestamp = time.time()

        # Copy hooks and add run-specific hooks
        run_hooks = self._hooks.copy()
        run_hooks.add_preparation(invalidate_state)
        run_hooks.add_post_execution(finish_cell_execution, Priority.LATE)
        run_hooks.add_on_finish(self.packages_callbacks.missing_packages_hook)
        run_hooks.add_on_finish(self._propagate_kernel_errors)

        # Rebuild graph with sourceful positions
        # Note, this is relatively expensive, but a reasonable tradeoff
        graph = self.graph
        if os.getenv("DEBUGPY_RUNNING"):
            graph = self.graph.copy(self.app_metadata.filename)

        runner = cell_runner.Runner(
            roots=roots,
            graph=graph,
            glbls=self.globals,
            excluded_cells=set(self.errors.keys()),
            debugger=self.debugger,
            execution_mode=self.reactive_execution_mode,
            execution_type=self.execution_type,
            execution_context=self._install_execution_context,
            hooks=run_hooks,
            get_inputs=self._read_inputs,
            executions=self._planned,
            plan_execution=self._plan_execution,
            user_config=self.user_config,
            executor=self._executor,
        )

        # I/O
        #
        # TODO(akshayka): when no logger is configured, log output is not
        #                 redirected to frontend (it's printed to console),
        #                 which is incorrect
        try:
            with self.autoreload_manager.run_scope():
                await runner.run_all(disabled_cells)
        finally:
            for workspace in workspaces:
                workspace.carried_values.clear()
        with self._state_lock:
            cells_with_stale_state = runner.resolve_state_updates(
                self.state_updates
            )
            self.state_updates.clear()
        return cells_with_stale_state

    def register_state_update(self, state: State[Any]) -> None:
        """Register a state object as having been updated.

        Should be called when a state's setter is called
        """
        from marimo._runtime.threads import is_marimo_thread

        ctx = get_context()
        execution = ctx.execution_context
        # A setter does not rerun the cell that called it unless the state
        # allows self-loops, so that cell's result must not read as outdated.
        self._update_variables(
            (
                name
                for name in self._bindings
                if self.globals.get(name) is state
            ),
            exempt_cell=execution.cell_id
            if execution is not None and not state.allow_self_loops
            else None,
        )
        if ctx.execution_context is not None:
            setter_cell_id = ctx.execution_context.cell_id
        else:
            # Setter called outside cell execution (e.g. from a widget
            # callback triggered by a frontend message, or an async
            # task). Use a sentinel that won't match any real cell,
            # so self-loop prevention is skipped.
            setter_cell_id = CellId_t("__external__")

        # When running in a mo.Thread, eagerly process state updates.
        if is_marimo_thread():
            cells_with_stale_state = self._find_cells_for_state(
                state, setter_cell_id
            )
            self.graph.set_stale(cells_with_stale_state, prune_imports=True)
            if not self.lazy():
                self._execute_stale_cells_callback()
            return

        # On the main thread, queue the update for the runner.
        with self._state_lock:
            self.state_updates[state] = setter_cell_id

        # Outside cell execution (async task, widget callback), nothing
        # else will flush the queue, so enqueue a run.
        if ctx.execution_context is None and not self.lazy():
            self._execute_stale_cells_callback()

    def _find_cells_for_state(
        self, state: State[Any], setter_cell_id: CellId_t
    ) -> set[CellId_t]:
        """Find cells that should re-run due to a state update.

        Returns cell IDs whose refs include the given state object,
        excluding the setter cell (unless allow_self_loops is True).
        """
        result: set[CellId_t] = set()
        for cid, cell in self.graph.cells.items():
            # No self-loops
            if cid == setter_cell_id and not state.allow_self_loops:
                continue
            for ref in cell.refs:
                # run this cell if any of its refs match the state object
                # by object ID (via is operator)
                if ref in self.globals and self.globals[ref] is state:
                    result.add(cid)
                    break  # cell already matched; skip remaining refs
        return result

    @kernel_tracer.start_as_current_span("delete_cell")
    async def delete_cell(self, request: DeleteCellCommand) -> None:
        """Delete a cell from kernel and graph."""
        cell_id = request.cell_id
        self._startup_cell_cache.invalidate(cell_id)
        if cell_id in self._pending_execution_requests:
            del self._pending_execution_requests[cell_id]

        if cell_id in self.graph.cells:
            await self._run_cells(
                self.mutate_graph(
                    execution_requests=[], deletion_requests=[request]
                )
            )

    @kernel_tracer.start_as_current_span("sync_graph")
    async def sync_graph(
        self,
        cells: dict[CellId_t, str],
        run_ids: list[CellId_t],
        delete_ids: list[CellId_t],
    ) -> None:
        """Synchronize kernel graph with file manager state.

        File manager is the source of truth after a reload. This method
        ensures the kernel graph matches file manager's state by:
        1. Deleting cells that file manager doesn't know about (orphaned)
        2. Deleting cells explicitly marked for deletion
        3. Running/updating cells that changed

        Args:
            cells: All cells known to file manager (cell_id -> code)
            run_ids: Cell IDs that should be executed/updated
            delete_ids: Cell IDs that should be deleted
        """
        # A file reload may change source positions even for unchanged code.
        self._startup_cell_cache.clear()

        # Find orphaned cells: in graph but not known to file manager
        orphaned_cells = set(self.graph.cells.keys()) - set(cells.keys())
        all_delete_ids = set(delete_ids) | orphaned_cells

        # Create execution requests for cells to run
        execution_requests = [
            ExecuteCellCommand(cell_id=cell_id, code=cells[cell_id])
            for cell_id in run_ids
        ]

        # Create deletion requests for all cells to delete
        deletion_requests = [
            DeleteCellCommand(cell_id=cell_id) for cell_id in all_delete_ids
        ]

        # Clean up pending requests for deleted cells
        for cell_id in all_delete_ids:
            if cell_id in self._pending_execution_requests:
                del self._pending_execution_requests[cell_id]

        # Use existing mutate_graph infrastructure to update the graph
        self.mutate_graph(execution_requests, deletion_requests)
        await self.run(execution_requests)

    @kernel_tracer.start_as_current_span("edit_cells")
    async def edit_cells(self, request: EditCellsCommand) -> None:
        """Apply a notebook edit to the graph, then run what follows from it.

        Code arrives with runs. A cell the kernel has run keeps its code
        until the next run carries new code, so typing is never compiled
        here. Source for cells absent from the graph is kept for their first
        run, so that run uses what the notebook has. Deletions
        and configs apply together, and only their consequences run.
        Those are the cells that depended on a deleted cell and, under
        autorun, stale cells the edit enabled, which run the code the
        kernel holds for them.
        """
        for cell_id, code in request.codes.items():
            self._startup_cell_cache.invalidate(cell_id, code)
            if cell_id not in self.graph.cells:
                self._pending_execution_requests[cell_id] = ExecuteCellCommand(
                    cell_id=cell_id, code=code
                )
        deletions = [
            DeleteCellCommand(cell_id=cell_id)
            for cell_id in request.delete_ids
        ]
        cells_to_run = self.mutate_graph([], deletions) if deletions else set()
        stale_cells = self._configure_cells(request.configs)
        if self.reactive_execution_mode == "autorun":
            cells_to_run |= stale_cells
        if cells_to_run:
            await self._run_cells(cells_to_run)

    def prepare_execution_requests(
        self,
        execution_requests: Sequence[ExecuteCellCommand],
        *,
        run_cell_ids: set[CellId_t] | None = None,
        deletion_requests: Sequence[DeleteCellCommand] = (),
    ) -> list[ExecuteCellCommand]:
        """Include pending ancestors before graph mutation, without executing.

        Mutation batches may register cells without running them. Only the
        requested run targets contribute implicit ancestors; edits and
        deletions override pending source. Pending requests are consumed by
        `mutate_graph`, once their replacement is applied.
        """
        requests = list(execution_requests)
        if (
            not requests
            or not self._pending_execution_requests
            or (run_cell_ids is not None and not run_cell_ids)
        ):
            return requests

        requested_ids = {request.cell_id for request in requests}
        deleted_ids = {request.cell_id for request in deletion_requests}
        pending = {
            cid: request
            for cid, request in self._pending_execution_requests.items()
            if cid not in requested_ids and cid not in deleted_ids
        }
        if not pending:
            return requests
        # Registered but unrun cells can bridge a run target to pending
        # ancestors. Reuse compiled cells for read-only dependency analysis;
        # replacements and deletions supersede old source.
        cells = {
            cid: cell
            for cid, cell in self.graph.cells.items()
            if cid not in requested_ids and cid not in deleted_ids
        }
        # SQL edge resolution is order-sensitive. Analyze the same
        # request-before-ancestor order that mutate_graph will receive.
        source_requests = {
            request.cell_id: request
            for request in [*requests, *pending.values()]
        }
        for request in source_requests.values():
            if request.cell_id in cells:
                continue
            cell = self.graph.cells.get(request.cell_id)
            if cell is None or cell.code != request.code:
                # Pending cells stay pending across many runs: compile each
                # once, not once per run request.
                cell = self._startup_cell_cache.peek(
                    request.cell_id, request.code
                )
            if cell is None:
                try:
                    cell = compile_cell(request.code, cell_id=request.cell_id)
                except Exception:  # noqa: S112
                    # Graph mutation reports compilation failures.
                    continue
                if request.cell_id in self._pending_execution_requests:
                    self._startup_cell_cache.store(
                        request.cell_id, request.code, cell, None
                    )
            cells[request.cell_id] = cell
        roots = requested_ids if run_cell_ids is None else run_cell_ids
        ancestors = dataflow.get_ancestors_from_cells(cells, roots)
        requests.extend(
            request for cid, request in pending.items() if cid in ancestors
        )
        return requests

    def _plan_execution(
        self, cell_id: CellId_t, planned: ExecutionAttempt | None = None
    ) -> ExecutionAttempt:
        """Plan an attempt for the cell's current source.

        An attempt planned earlier is kept while it still describes that
        source. One planned for source a nested command has since changed
        is superseded, so no attempt runs code other than its own.
        """
        metadata = self.cell_metadata.get(cell_id)
        if metadata is not None and metadata.code is not None:
            code, code_fingerprint = metadata.code, metadata.code_fingerprint
        else:
            code, code_fingerprint = self.graph.cells[cell_id].code, None
        if planned is not None:
            if planned.code == code:
                return planned
            planned.supersede()
        return ExecutionAttempt.plan(cell_id, code, code_fingerprint)

    @kernel_tracer.start_as_current_span("run")
    async def run(
        self,
        execution_requests: Sequence[ExecuteCellCommand],
        *,
        discard_after_interrupt: bool = True,
    ) -> list[ExecuteCellCommand]:
        """Run cells and their descendants.

        The cells may be cells already existing in the graph or new cells.
        Adds the cells in `execution_requests` to the graph before running
        them. If the cells have unregistered ancestors, these are also run,
        allowing frontends to incrementally instantiate a notebook.

        Cells may use top-level await, which is why this function is async.

        Args:
            execution_requests: The cells to run, with the code to register
                for each.
            discard_after_interrupt: Drop requests created before the last
                interrupt, so one interrupt also clears what the browser
                queued behind it. A host cancels its runs by id instead.

        Returns:
            The requests discarded because an interrupt preceded them.
        """

        async def _run_with_pending_requests(
            execution_requests: Sequence[ExecuteCellCommand],
        ) -> None:
            requests = self.prepare_execution_requests(execution_requests)
            await self._run_cells(
                self.mutate_graph(
                    requests,
                    deletion_requests=[],
                )
            )

        if (
            self.last_interrupt_timestamp is None
            or not discard_after_interrupt
        ):
            await _run_with_pending_requests(execution_requests)
            return []

        # Filter out requests that were created before the last interruption
        filtered_requests: list[ExecuteCellCommand] = []
        discarded: list[ExecuteCellCommand] = []
        for request in execution_requests:
            if request.timestamp < self.last_interrupt_timestamp:
                discarded.append(request)
                CellNotificationUtils.broadcast_error(
                    data=[MarimoInterruptionError()],
                    clear_console=False,
                    cell_id=request.cell_id,
                    code=request.code,
                )

                # TODO(akshayka): This hack is needed because the FE
                # sets status to queued when a cell is manually run; remove
                # once setting status to queued on receipt of request is moved
                # to backend (which will require moving execution requests to
                # a dedicated multiprocessing queue and processing execution
                # requests in a background thread).
                CellNotificationUtils.broadcast_status(
                    cell_id=request.cell_id,
                    status="idle",
                )

            else:
                filtered_requests.append(request)

        await _run_with_pending_requests(filtered_requests)
        return discarded

    @kernel_tracer.start_as_current_span("pdb_request")
    async def pdb_request(self, cell_id: CellId_t) -> None:
        if (
            self.debugger is None
            or cell_id not in self.debugger._last_tracebacks
            or cell_id not in self.graph.cells
        ):
            return

        with (
            command_console(cell_id, PdbOutputNotification),
            self._install_execution_context(cell_id),
        ):
            self.debugger.post_mortem_by_cell_id(
                cell_id,
                stdin=PdbInput(self.stream, cell_id)
                if isinstance(self.stream, ThreadSafeStream)
                else None,
            )

    @kernel_tracer.start_as_current_span("rename_file")
    async def rename_file(self, filename: str) -> None:
        self._startup_cell_cache.clear()
        self.globals["__file__"] = filename
        self.app_metadata.filename = filename
        self.packages_callbacks.rename_file(filename)
        roots: set[CellId_t] = set()
        for cell in self.graph.cells.values():
            if "__file__" in cell.refs:
                roots.add(cell.cell_id)
        await self.maybe_autorun_cells(roots)

    @kernel_tracer.start_as_current_span("run_scratchpad")
    async def run_scratchpad(
        self, code: str, *, code_fingerprint: str | None = None
    ) -> None:
        execution = ExecutionAttempt.plan(
            SCRATCH_CELL_ID, code, code_fingerprint
        )
        with execution.activate():
            try:
                await self._run_scratchpad(code, execution)
            finally:
                execution.finish()

    async def _run_scratchpad(
        self, code: str, execution: ExecutionAttempt
    ) -> None:
        roots = {SCRATCH_CELL_ID}
        if (models := get_context().ui_element_registry.models) is not None:
            models.invalidate(SCRATCH_CELL_ID)

        # If cannot compile, don't run
        cell, error = self._try_compiling_cell(SCRATCH_CELL_ID, code, [])
        if error:
            # Surface the diagnostic on stderr so SSE clients (e.g. the
            # /api/kernel/execute CLI path) see it — compile errors
            # never hit `write_traceback`, so without this the error
            # only reaches the `CellNotification` side channel and
            # the SSE `done` event drops it.
            CellNotificationUtils.broadcast_console_output(
                channel=CellChannel.STDERR,
                mimetype="text/plain",
                data=error.describe(),
                cell_id=SCRATCH_CELL_ID,
                status=None,
            )
            CellNotificationUtils.broadcast_error(
                data=[error],
                clear_console=False,
                cell_id=SCRATCH_CELL_ID,
                code=code,
            )
            CellNotificationUtils.broadcast_status(
                cell_id=SCRATCH_CELL_ID,
                status="idle",
            )
            return
        elif not cell:
            return
        cell.defs.clear()  # remove definitions
        cell.refs.clear()  # remove references

        # Create graph of just the scratchpad cell
        graph = dataflow.DirectedGraph()
        graph.register_cell(SCRATCH_CELL_ID, cell)

        # Copy hooks and add scratchpad-specific hooks
        scratchpad_hooks = self._hooks.copy()
        scratchpad_hooks.add_on_finish(
            self.packages_callbacks.missing_packages_hook
        )

        runner = cell_runner.Runner(
            roots=roots,
            graph=graph,
            glbls=copy(self.globals),
            excluded_cells=set(),
            debugger=self.debugger,
            execution_mode=self.reactive_execution_mode,
            execution_type=self.execution_type,
            execution_context=self._install_execution_context,
            hooks=scratchpad_hooks,
            get_inputs=self._read_inputs,
            executions={SCRATCH_CELL_ID: execution},
            user_config=self.user_config,
            executor=self._executor,
        )

        with self.autoreload_manager.run_scope():
            await runner.run_all()

        # Flush any state updates queued during scratchpad execution
        # (e.g., from widget .observe() callbacks that call mo.state
        # setters). Without this, state updates are queued but never
        # processed, so downstream cells don't re-run.
        if self.state_updates:
            await self._run_cells(set())

    @kernel_tracer.start_as_current_span("run_stale_cells")
    async def run_stale_cells(self) -> None:
        cells_to_run: set[CellId_t] = set()
        if self._pending_execution_requests:
            cells_to_run |= set(self._pending_execution_requests.keys())
            self.mutate_graph(
                list(self._pending_execution_requests.values()),
                deletion_requests=[],
                cells_starting_stale=cells_to_run,
            )
            self._pending_execution_requests = {}

        disabled_cells = self.graph.disabled_cells()
        for cid, cell_impl in self.graph.cells.items():
            if cell_impl.stale and cid not in disabled_cells:
                cells_to_run.add(cid)

        await self._run_cells(
            dataflow.transitive_closure(
                self.graph,
                cells_to_run,
                relatives=dataflow.get_import_block_relatives(self.graph),
            ),
            disabled_cells,
        )

    @kernel_tracer.start_as_current_span("set_cell_config")
    async def set_cell_config(self, request: UpdateCellConfigCommand) -> None:
        """Update cell configs.

        Cells that are enabled (via config) but stale are run as a side-effect.
        """
        stale_cells = self._configure_cells(request.configs)
        if stale_cells and self.reactive_execution_mode == "autorun":
            await self._run_cells(stale_cells)

    def _configure_cells(
        self, configs: dict[CellId_t, dict[str, Any]]
    ) -> set[CellId_t]:
        """Apply cell configs and return the stale cells they enabled."""
        stale_cells: set[CellId_t] = set()
        for cell_id, config in configs.items():
            metadata = self.cell_metadata.setdefault(cell_id, CellMetadata())
            merged = CellConfig.from_dict(metadata.config.asdict())
            merged.configure(config)
            metadata.config = merged
            cell = self.graph.cells.get(cell_id)
            if cell is None:
                continue
            cell.configure(config)
            if cell.config.disabled:
                self.graph.disable_cell(cell_id)
            else:
                stale_cells |= self.graph.enable_cell(cell_id)
        return stale_cells

    @kernel_tracer.start_as_current_span("set_user_config")
    def set_user_config(self, request: UpdateUserConfigCommand) -> None:
        if request.edited_paths is not None:
            config = self.user_config.to_dict()
            for path in request.edited_paths:
                if any(
                    path[: len(override)] == override
                    or override[: len(path)] == path
                    for override in self.config_overrides
                ):
                    continue
                source: Any = request.config
                target: Any = config
                for key in path[:-1]:
                    source = source.get(key, {})
                    target = target.setdefault(key, {})
                if path[-1] in source:
                    target[path[-1]] = deepcopy(source[path[-1]])
                else:
                    target.pop(path[-1], None)
            self._update_runtime_from_user_config(
                MarimoConfig.from_dict(config)
            )
            return
        # A settings update contains a full snapshot; only changed values are
        # new explicit overrides, not unchanged file/environment settings.
        previous_config = self.user_config.to_dict()
        for path in config_paths(cast(dict[str, Any], request.config)):
            before: Any = previous_config
            after: Any = request.config
            for key in path:
                before = before.get(key) if isinstance(before, dict) else None
                after = after[key]
            if before != after:
                self.config_overrides.add(path)
        self._update_runtime_from_user_config(
            MarimoConfig.from_dict(request.config)
        )

    @kernel_tracer.start_as_current_span("set_ui_element_value")
    async def set_ui_element_value(
        self,
        request: UpdateUIElementCommand,
        *,
        notify_frontend: bool,
    ) -> bool:
        """Set the value of a UI element bound to a global variable.

        Runs cells that reference the UI element by name.

        Args:
            request: The UI element update command.
            notify_frontend: Whether to broadcast the new value back to
                the frontend via a `marimo-ui-value-update` message.
                Set `False` for user-initiated updates from the frontend
                (the frontend already has the value locally;
                re-broadcasting causes redundant traffic and, on transports
                with non-negligible round-trip latency (LSP, remote
                kernels), can visibly snap the rendered widget backward to
                a stale value). Set `True` for genuinely
                kernel-initiated changes (e.g. code_mode's
                `set_ui_value`) where the frontend has no other way to
                learn about the update.

        Returns True if any ui elements were set, False otherwise
        """
        # Resolve lenses on request, if any: any element that is a view
        # of another parent element is resolved to its parent. In particular,
        # interacting with a view triggers reactive execution through the
        # source (parent).
        ctx = get_context()
        resolved_requests: dict[UIElementId, Any] = {}
        pending_edits = request.clone_edits.copy()
        clone_edits: dict[
            UIElementId, list[tuple[UIElement[Any, Any], str]]
        ] = {}
        referring_cells: set[CellId_t] = set()
        ui_element_registry = ctx.ui_element_registry
        for object_id, value in request.ids_and_values:
            try:
                resolved_id, resolved_value = ui_element_registry.resolve_lens(
                    object_id, value
                )
            except (KeyError, RuntimeError):
                # Attempt to set the UI element in a child context (app).
                for child_context in ctx.children:
                    if (
                        child_context.app is not None
                        and await child_context.app.set_ui_element_value(
                            UpdateUIElementCommand(
                                object_ids=[object_id],
                                values=[value],
                                request=request.request,
                            ),
                            notify_frontend=notify_frontend,
                        )
                    ):
                        bindings = [
                            name
                            for name, value in self.globals.items()
                            # child_context.app is an InternalApp object
                            if value is child_context.app._app
                        ]
                        for binding in bindings:
                            referring_cells.update(
                                self.graph.get_referring_cells(
                                    binding, language="python"
                                )
                            )

                # KeyError: Trying to access an unnamed UIElement
                # RuntimeError: UIElement was deleted somehow
                LOGGER.debug(
                    "Could not resolve UIElement with id%s", object_id
                )
                continue
            if resolved_id in resolved_requests:
                parent = ui_element_registry.get_object(resolved_id)
                resolved_value = parent._merge_updates(
                    resolved_requests[resolved_id], resolved_value
                )
            if edit := pending_edits.pop(object_id, None):
                child = ui_element_registry.get_object(object_id)
                if child._is_clone:
                    clone_edits.setdefault(resolved_id, []).append(
                        (child, edit)
                    )
            resolved_requests[resolved_id] = resolved_value
        del request

        updates = []
        for object_id, value in resolved_requests.items():
            try:
                component = ui_element_registry.get_object(object_id)
                LOGGER.debug(
                    "Setting value on UIElement with id %s, value %s",
                    object_id,
                    value,
                )
            except KeyError:
                # KeyError: A UI element may go out of scope if it was not
                # assigned to a global variable
                LOGGER.debug("Could not find UIElement with id %s", object_id)
                continue

            cell_id = ui_element_registry.get_cell(object_id)
            updates.append((component, cell_id, value))

        return await self.apply_ui_updates(
            updates,
            referring_cells,
            notify_frontend=notify_frontend,
            clone_edits=clone_edits,
        )

    async def apply_ui_updates(
        self,
        updates: list[tuple[UIElement[Any, Any], CellId_t, Any]],
        referring_cells: set[CellId_t],
        *,
        notify_frontend: bool,
        write_id: str | None = None,
        by_instance: bool = False,
        clone_edits: dict[UIElementId, list[tuple[UIElement[Any, Any], str]]]
        | None = None,
    ) -> bool:
        ctx = get_context()
        updated_components: list[UIElement[Any, Any]] = []
        changed_names: set[str] = set()
        for component, cell_id, value in updates:
            object_id = component._id
            with (
                command_console(cell_id, CallbackOutputNotification),
                self._install_execution_context(
                    cell_id, setting_element_value=True
                ),
            ):
                try:
                    update_error = None
                    component._update(value)
                except MarimoConvertValueException as exc:
                    update_error = str(exc) or type(exc).__name__
                    # Internal marimo error
                    sys.stderr.write(
                        "An exception was raised when updating a UIElement's "
                        "value. This is a bug in marimo. Please copy "
                        "the below traceback and paste it in an "
                        "issue: https://github.com/marimo-team/marimo/issues\n"
                    )
                    tmpio = io.StringIO()
                    traceback.print_exc(file=tmpio)
                    tmpio.seek(0)
                    write_traceback(tmpio.read())
                    # Don't run referring elements of this UI element
                    continue
                except Exception as exc:
                    update_error = str(exc) or type(exc).__name__
                    sys.stderr.write(
                        "An exception was raised by a "
                        "UIElement's on_change handler:\n"
                    )

                    tmpio = io.StringIO()
                    traceback.print_exc(file=tmpio)
                    tmpio.seek(0)
                    write_traceback(tmpio.read())
                else:
                    updated_components.append(component)
                    if notify_frontend:
                        broadcast_notification(
                            UIElementMessageNotification(
                                ui_element=object_id,
                                message={
                                    "type": "marimo-ui-value-update",
                                    "value": value,
                                },
                            ),
                            self.stream,
                        )
                finally:
                    # The value is already set if on_change fails or is interrupted.
                    if (models := ctx.ui_element_registry.models) is not None:
                        models.report_value(
                            component, write_id, error=update_error
                        )
                        # A parent can supersede a draft or raise after assignment.
                        # Settle each token against the published value either way.
                        if clone_edits:
                            for child, edit in clone_edits.get(object_id, ()):
                                models.post(
                                    child,
                                    {
                                        "type": "marimo.clone.confirmed",
                                        "objectId": child._id,
                                        "edit": edit,
                                    },
                                )
            if write_id is not None or by_instance:
                # A stale binding can still refer to an earlier instance
                # with the same legacy object ID.
                bound_names = {
                    name
                    for name, element in ctx.ui_element_registry.iter_bindings()
                    if element is component
                }
            else:
                bound_names = {
                    name
                    for name in ctx.ui_element_registry.bound_names(object_id)
                    if not is_local(name)
                }
            changed_names.update(bound_names)

        await self.propagate_ui_changes(changed_names, referring_cells)

        for component in updated_components:
            try:
                component._on_update_completion()
            except Exception:
                # Internal marimo error
                sys.stderr.write(
                    "An exception was raised when completing a UIElement's"
                    "update. This is a bug in marimo. "
                    "Please copy the below traceback and paste it in an "
                    "issue: https://github.com/marimo-team/marimo/issues\n"
                )
                tmpio = io.StringIO()
                traceback.print_exc(file=tmpio)
                tmpio.seek(0)
                write_traceback(tmpio.read())

        return bool(updated_components) or bool(referring_cells)

    async def propagate_ui_changes(
        self, bound_names: set[str], referring_cells: set[CellId_t]
    ) -> None:
        if bound_names:
            self._update_variables(bound_names)
            for name in bound_names:
                try:
                    # subtracting self.graph.definitions[name]: never rerun the
                    # cell that created the name
                    referring_cells |= self.graph.get_referring_cells(
                        name, language="python"
                    ) - self.graph.get_defining_cells(name)
                except Exception:
                    # This is a serious bug that should never be triggered;
                    # it means that we couldn't find a UIElement object
                    # that should exist.
                    sys.stderr.write(
                        "An exception was raised when finding cells that "
                        f"refer to a UIElement value, for bound name {name}. "
                        "This is a bug in marimo. "
                        "Please copy the below traceback and paste it in an "
                        "issue: https://github.com/marimo-team/marimo/issues\n"
                    )
                    tmpio = io.StringIO()
                    traceback.print_exc(file=tmpio)
                    tmpio.seek(0)
                    write_traceback(tmpio.read())
                    # Entering undefined behavior territory ...
                    continue

        if self.reactive_execution_mode == "autorun":
            await self._run_cells(referring_cells)
        else:
            # Any cells referring to a UI element cannot be import cells,
            # so not necessary to specify `prune_imports`.
            self.graph.set_stale(referring_cells)
            # Process any state updates that may have been queued by the
            # on_change handlers.
            await self._run_cells(set())

    def get_ui_initial_value(self, object_id: str) -> Any:
        """Get an initial value for a UIElement, if any.

        Initial values are optionally populated during instantiation.

        Args:
            object_id (str): ID of UIElement.

        Returns:
            Any: Initial value of UI element, if any.

        Raises:
            KeyError: If object_id not found.
        """
        return self.ui_initializers[object_id]

    def reset_ui_initializers(self) -> None:
        self.ui_initializers = {}

    @kernel_tracer.start_as_current_span("function_call_request")
    async def function_call_request(
        self, request: InvokeFunctionCommand, *, model_call: bool = False
    ) -> tuple[HumanReadableStatus, JSONType, bool]:
        """Execute a function call.

        If the function is not found, children contexts are also searched.

        Args:
            request (InvokeFunctionRequest): The function call request.
            model_call (bool): Validate model arguments and keep failures private.

        Returns:
            tuple[HumanReadableStatus, JSONType, bool]: A tuple containing:
                - status: Human readable status of the function call
                - payload: The function return value
                - found: True if the function was found, False otherwise
        """
        ctx = get_context()
        if model_call:
            models = ctx.ui_element_registry.models
            function = (
                models.resolve_call(
                    ModelId(request.namespace), request.function_name
                )
                if models is not None
                else None
            )
            if function is None:
                return (
                    HumanReadableStatus(
                        code="error", message="Unknown model function"
                    ),
                    None,
                    False,
                )
        else:
            function = ctx.function_registry.get_function(
                request.namespace, request.function_name
            ) or ctx.ui_element_registry.legacy_function(
                UIElementId(request.namespace), request.function_name
            )
        error_title, error_message = "", ""

        def debug(title: str, message: str) -> None:
            LOGGER.debug("%s: %s", title, message)

        if function is None:
            for child_context in ctx.children:
                if child_context.app is not None:
                    (
                        status,
                        response,
                        found,
                    ) = await child_context.app.function_call(request)
                    if found:
                        return status, response, found
            found = False
            error_title = "Function not found"
            error_message = f"Could not find function given request: {request}"
            debug(error_title, error_message)
            # Logged at warning level so the field trigger is visible in
            # production. The requested namespace missing from the registry is
            # the signature of a frontend/kernel object-id desync; the set of
            # registered namespaces lets us compare object-id (cell) prefixes
            # to tell an unknown cell apart from a stale one. Object-ids and
            # filenames only, never argument values.
            LOGGER.warning(
                "Function call not found "
                "(pid=%s, notebook=%s, namespace=%s, function=%s, "
                "namespace_registered=%s, registered_namespace_count=%d, "
                "registered_namespaces=%s, child_contexts_searched=%d)",
                os.getpid(),
                self.app_metadata.filename,
                request.namespace,
                request.function_name,
                request.namespace in ctx.function_registry.namespaces,
                len(ctx.function_registry.namespaces),
                sorted(ctx.function_registry.namespaces),
                sum(1 for child in ctx.children if child.app is not None),
            )
        elif function.cell_id is None:
            found = True
            error_title = "Function not associated with cell"
            error_message = (
                f"Attempted to call a function without a cell id: {request}"
            )
            debug(error_title, error_message)
        else:
            found = True
            LOGGER.debug("Executing RPC %s", request.function_name)
            with (
                command_console(function.cell_id, CallbackOutputNotification),
                self._install_execution_context(cell_id=function.cell_id),
                ctx.provide_ui_ids(str(uuid4())),
            ):
                # Usually UI element IDs are deterministic, based on
                # cell id, so that element values can be matched up
                # with objects on notebook/app re-connection.
                #
                # We're using a non-deterministic ID prefix so that
                # UI elements created in an RPC shouldn't evict UI
                # elements associated with its owning cell. But that
                # means we won't be able to restore their values
                # on reconnection.
                #
                # TODO(akshayka): Do UI elements created in function calls
                # get cleared from the FE registry? This could be a leak.
                try:
                    response = cast(
                        JSONType,
                        function(request.args, strict_numbers=model_call),
                    )
                    if asyncio.iscoroutine(response):
                        response = await response
                        return HumanReadableStatus(code="ok"), response, found
                    return (
                        HumanReadableStatus(code="ok"),
                        response,
                        found,
                    )
                except MarimoInterrupt:
                    error_title = "Interrupted"
                    error_message = f"Function call ({request.function_name}) was interrupted by the user"
                    debug(error_title, error_message)
                except Exception as e:
                    error_title = "Exception"
                    if model_call:
                        # Only the caller receives a model error, never the shared console.
                        error_message = str(e) or type(e).__name__
                    else:
                        error_message = f"Function call (name: {request.function_name}, args: {request.args}) failed with exception {e!s}"
                        LOGGER.info(error_message, exc_info=True)
                        debug(error_title, error_message)

        # Couldn't call function, or function call failed
        return (
            HumanReadableStatus(
                code="error", title=error_title, message=error_message
            ),
            None,
            found,
        )

    @kernel_tracer.start_as_current_span("instantiate")
    async def instantiate(self, request: CreateNotebookCommand) -> None:
        """Instantiate the kernel with cells and UIElement initial values

        During instantiation, UIElements can check for an initial value
        with `get_initial_value`
        """
        # A lifespan can only be entered once, but a kernel can be asked to
        # instantiate again.
        if self._lifespan is not None and not self._lifespan_entered:
            await self._lifespan.__aenter__()
            self._lifespan_entered = True

        self.load_dotenv()

        if self._instantiated:
            return
        self._instantiated = True
        if self.graph.cells:
            LOGGER.info("App is already instantiated, skipping instantiation.")
            return

        # Handle markdown cells specially during kernel-ready initialization
        execution_requests = {
            er.cell_id: er for er in request.execution_requests
        }
        try:
            self._handle_markdown_cells_on_instantiate(execution_requests)

            if request.auto_run:
                self.reset_ui_initializers()
                for (
                    object_id,
                    initial_value,
                ) in request.set_ui_element_value_request.ids_and_values:
                    self.ui_initializers[object_id] = initial_value

                await self.run(list(execution_requests.values()))
                self.reset_ui_initializers()
            else:
                self._pending_execution_requests = execution_requests
        finally:
            # Only lazy startup requests can still use compiled results.
            self._startup_cell_cache.retain(self._pending_execution_requests)

    def _handle_markdown_cells_on_instantiate(
        self, execution_requests: dict[CellId_t, ExecuteCellCommand]
    ) -> None:
        """Render eligible Markdown cells and remove them from pending runs."""
        from marimo._output.md import md

        requests = tuple(execution_requests.values())
        for cell_id, content in self._startup_markdown(requests):
            mimetype, html_content = md(content)._mime_()
            request = execution_requests.pop(cell_id)
            self._startup_cell_cache.invalidate(cell_id)
            execution = ExecutionAttempt.plan(
                cell_id, request.code, request.code_fingerprint
            )
            execution.start()
            with execution.activate():
                CellNotificationUtils.broadcast_output(
                    channel=CellChannel.OUTPUT,
                    mimetype=mimetype,
                    data=html_content,
                    cell_id=cell_id,
                    status="idle",
                )
            execution.finish()

    def _startup_markdown(
        self, requests: Iterable[ExecuteCellCommand]
    ) -> Iterator[tuple[CellId_t, str]]:
        """Cache startup compilation and yield static Markdown once `mo` is defined."""
        waiting: list[tuple[CellId_t, str]] = []
        exports_mo = False
        for request in requests:
            cell_id = request.cell_id
            cell, error = self._try_compiling_cell(cell_id, request.code, [])
            self._startup_cell_cache.store(cell_id, request.code, cell, error)
            if cell is None or error is not None:
                continue
            if cell.markdown is not None:
                if exports_mo:
                    yield cell_id, cell.markdown
                else:
                    waiting.append((cell_id, cell.markdown))
            elif not exports_mo and "mo" in cell.defs:
                exports_mo = True
                yield from waiting
                waiting.clear()

    def load_dotenv(self) -> None:
        dotenvs = default_if_unset(self.user_config.runtime.dotenv, [])
        if not isinstance(dotenvs, list):
            LOGGER.warning("dotenv configuration is not a list")
            return

        for env in dotenvs:
            try:
                DotEnvReader(env).load()
            except Exception as e:
                LOGGER.error("Failed to load dotenv file %s", env, exc_info=e)

    async def handle_message(self, request: CommandMessage) -> None:
        """Handle a message from the client.

        Coarsely locks globals to avoid race conditions with code completion;
        acquiring an RLock costs ~100ns so the overhead is negligible.
        """
        LOGGER.debug("Acquiring globals lock to handle request %s", request)
        # Link kernel spans to the trace of the originating HTTP request (if
        # the request carried W3C trace headers), so distributed traces span
        # the server and the kernel.
        http_request = getattr(request, "request", None)
        headers = getattr(http_request, "headers", None)
        with self.lock_globals(), attach_trace_context(headers):
            LOGGER.debug("Handling control request: %s", request)
            await self.router.dispatch(request)
            LOGGER.debug("Handled control request: %s", request)

    def get_sql_connection(
        self, variable_name: str
    ) -> tuple[SQLConnectionType | None, str | None]:
        """
        Fetch the SQL connection associated with the given variable name.
        Returns the connection if it supports query or catalog operations, or an error message if not.
        """
        variable_name = cast(VariableName, variable_name)

        try:
            engine_val = self.globals.get(variable_name)
            engines = get_engines_from_variables([(variable_name, engine_val)])
            if engines is None or len(engines) == 0:
                return None, "Engine not found"
            engine = engines[0][1]
            if isinstance(engine, (QueryEngine, EngineCatalog)):
                return engine, None
            else:
                return (
                    None,
                    "Connection does not support query or catalog operations",
                )
        except Exception as e:
            LOGGER.warning(
                "Failed to get engine %s", variable_name, exc_info=e
            )
            return None, str(e)


@dataclasses.dataclass
class _LaunchStreams:
    """Superset of `KernelStreams` carrying the subprocess bootstrap pieces."""

    stream: ThreadSafeStream
    stdout: ThreadSafeStdout | None
    stderr: ThreadSafeStderr | None
    stdin: ThreadSafeStdin | None
    debugger: marimo_pdb.MarimoPdb | None
    pipe: TypedConnection[KernelMessage] | None

    @property
    def kernel_streams(self) -> KernelStreams:
        return KernelStreams(
            stream=self.stream,
            stdout=self.stdout,
            stderr=self.stderr,
            stdin=self.stdin,
        )

    def close(self, use_fd_redirect: bool) -> None:
        if not use_fd_redirect:
            from marimo._messaging.thread_local_streams import (
                clear_thread_local_streams,
            )

            clear_thread_local_streams()

        if isinstance(self.pipe, connection.Connection):
            self.pipe.close()


def _bootstrap_subprocess(
    parent_pid: int | None,
    log_level: int | None,
    is_subprocess: bool,
) -> Callable[[], asyncio.AbstractEventLoop] | None:
    # Returns a loop factory only on Windows 3.14+; elsewhere either mutates
    # the loop policy or does nothing.
    if log_level is not None:
        _loggers.set_level(log_level)

    if not is_subprocess:
        return None

    # The server can interrupt the kernel as soon as it connects, and the
    # default action for SIGINT would end the process. No user code runs
    # until the interrupt handler is installed, so an early interrupt has
    # nothing to stop and is ignored.
    restore_signals(sigint=signal.SIG_IGN)

    # Become the leader of a new session/process group before connecting
    # back to the parent, to avoid race conditions with the parent
    # process (which assumes its child is in another process group).
    if sys.platform != "win32":
        os.setsid()
        # The direct parent may be a launcher such as uv; also probe
        # the server pid so its ungraceful death is still detected.
        start_parent_poller(os.getppid(), ancestor_pid=parent_pid)
    else:
        ignore_console_ctrl_c()

    # The runtime process inherits the server's loop policy. On Windows, we
    # restore the event loop policy to the default ProactorEventLoop, so
    # user code can use asyncio.create_subprocess_exec and other APIs that
    # the SelectorEventLoop does not implement.
    if sys.platform == "win32":
        if sys.version_info >= (3, 14):
            # Event loop policies are deprecated in Python 3.14
            return asyncio.ProactorEventLoop
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    return None


@contextlib.contextmanager
def _maybe_profile(profile_path: str | None) -> Iterator[None]:
    if profile_path is None:
        yield
        return

    import cProfile

    profiler = cProfile.Profile()
    profiler.enable()
    try:
        yield
    finally:
        profiler.disable()
        profiler.dump_stats(profile_path)


class StreamSocket(NamedTuple):
    """Loopback listener the kernel connects to for its output stream."""

    address: str | tuple[str, int]
    authkey: bytes


def _create_streams(
    stream_target: connection.Connection | StreamSocket | None,
    stream_queue: QueueType[KernelMessage] | None,
    input_queue: QueueType[InputReply],
    is_edit_mode: bool,
    should_redirect_stdio: bool,
    use_fd_redirect: bool,
) -> _LaunchStreams | None:
    # Returns None when the socket fails to connect; callers should bail out.
    pipe: TypedConnection[KernelMessage] | None = None
    if isinstance(stream_target, StreamSocket):
        n_tries = 0
        last_error: BaseException | None = None
        while n_tries < 100:
            try:
                pipe = TypedConnection[KernelMessage].of(
                    connection.Client(
                        stream_target.address, authkey=stream_target.authkey
                    )
                )
                break
            except Exception as e:
                last_error = e
                n_tries += 1
                time.sleep(0.01)

        if n_tries == 100 or pipe is None:
            # The parent may still be waiting for this subprocess to connect,
            # but startup now watches kernel liveness and will abort if the
            # kernel exits. Log the cause so the failure is diagnosable
            # instead of opaque.
            LOGGER.error(
                "marimo kernel subprocess failed to connect to %s "
                "after %d attempts",
                stream_target.address,
                n_tries,
                exc_info=last_error,
            )
            return None
    elif stream_target is not None:
        # Tells the server that bootstrap is done, as connecting does above.
        stream_target.send_bytes(b"")
        pipe = TypedConnection[KernelMessage].of(stream_target)

    if pipe is not None:
        stream = ThreadSafeStream(
            pipe=pipe,
            input_queue=input_queue,
            redirect_console=should_redirect_stdio,
        )
    elif stream_queue is not None:
        stream = ThreadSafeStream(
            pipe=QueuePipe(stream_queue),
            input_queue=input_queue,
            redirect_console=should_redirect_stdio,
        )
    else:
        raise RuntimeError(
            "One of stream_queue and stream_target must be non None"
        )

    stdout = (
        ThreadSafeStdout(stream, forward_os_streams=use_fd_redirect)
        if should_redirect_stdio
        else None
    )
    stderr = (
        ThreadSafeStderr(stream, forward_os_streams=use_fd_redirect)
        if should_redirect_stdio
        else None
    )
    # TODO(akshayka): stdin in run mode? input(prompt) uses stdout, which
    # isn't currently available in run mode.
    stdin = ThreadSafeStdin(stream) if is_edit_mode else None
    debugger = (
        marimo_pdb.MarimoPdb(stdout=stdout, stdin=stdin)
        if is_edit_mode and not bool(os.getenv("DEBUGPY_RUNNING"))
        else None
    )
    return _LaunchStreams(
        stream=stream,
        stdout=stdout,
        stderr=stderr,
        stdin=stdin,
        debugger=debugger,
        pipe=pipe,
    )


def _install_subprocess_handlers(
    kernel: Kernel,
    interrupt_queue: QueueType[bool] | None,
) -> None:
    # Subprocess kernels don't share state with the host, so they need
    # their own formatter import hooks and signal handlers.
    from marimo._output.formatters.formatters import register_formatters

    register_formatters()

    signal.signal(signal.SIGINT, handlers.construct_interrupt_handler())

    if sys.platform == "win32":
        if interrupt_queue is not None:
            Win32InterruptHandler(interrupt_queue).start()
        # windows doesn't handle SIGTERM
        signal.signal(
            signal.SIGBREAK, handlers.construct_sigterm_handler(kernel)
        )
    else:
        signal.signal(
            signal.SIGTERM, handlers.construct_sigterm_handler(kernel)
        )


def launch_kernel(
    control_queue: QueueType[CommandMessage],
    set_ui_element_queue: QueueType[BatchableCommand],
    completion_queue: QueueType[OutOfBandCommand],
    input_queue: QueueType[InputReply],
    stream_queue: QueueType[KernelMessage] | None,
    stream_target: connection.Connection | StreamSocket | None,
    is_edit_mode: bool,
    configs: dict[CellId_t, CellConfig],
    app_metadata: AppMetadata,
    user_config: MarimoConfig,
    virtual_file_storage: VirtualFileStorageType | None,
    redirect_console_to_browser: bool,
    interrupt_queue: QueueType[bool] | None = None,
    profile_path: str | None = None,
    log_level: int | None = None,
    is_ipc: bool = False,
    parent_pid: int | None = None,
    config_overrides: tuple[ConfigPath, ...] = (),
) -> None:
    is_subprocess = is_edit_mode or is_ipc
    with contextlib.ExitStack() as startup:
        # Threaded kernels share sys.path with the server and other sessions.
        if is_subprocess:
            startup.enter_context(_startup_imports(app_metadata.filename))

        from marimo._runtime.kernel_lifecycle import (
            KernelArgs,
            kernel_session,
            listen_messages,
            threaded_queue_reader,
        )

        LOGGER.debug("Launching kernel")
        loop_factory = _bootstrap_subprocess(
            parent_pid, log_level, is_subprocess
        )

        with _maybe_profile(profile_path):
            should_redirect_stdio = is_edit_mode or redirect_console_to_browser
            # Only use os.dup2-based fd redirection in process-based modes
            # (edit mode / IPC).  Thread-based run mode uses the lighter-weight
            # thread-local proxy instead to avoid process-global fd mutations.
            use_fd_redirect = is_subprocess
            streams = _create_streams(
                stream_target,
                stream_queue,
                input_queue,
                is_edit_mode,
                should_redirect_stdio,
                use_fd_redirect,
            )
            if streams is None:
                return

            with kernel_session(
                KernelArgs(
                    streams=streams.kernel_streams,
                    debugger=streams.debugger,
                    configs=configs,
                    app_metadata=app_metadata,
                    user_config=user_config,
                    config_overrides=config_overrides,
                    defer_import_paths=is_subprocess,
                    mode=SessionMode.EDIT if is_edit_mode else SessionMode.RUN,
                    control_queue=control_queue,
                    set_ui_element_queue=set_ui_element_queue,
                    virtual_file_storage=virtual_file_storage,
                )
            ) as (kernel, _ctx):
                if is_edit_mode:
                    # out-of-band commands are only processed in edit mode
                    kernel.start_out_of_band_worker(completion_queue)

                if is_subprocess:
                    _install_subprocess_handlers(kernel, interrupt_queue)

                # The control loop is asynchronous so that (a) user code can use
                # top-level await, and (b) background asyncio tasks created by
                # user code (via create_task / ensure_future) are not starved by
                # a blocking queue.get().  The queue read is offloaded to a
                # thread via run_in_executor; avoid adding further async
                # primitives elsewhere in the runtime unless there is a very
                # good reason.
                async def run_control_loop() -> None:
                    if is_subprocess:
                        startup.close()
                        kernel.install_import_paths()
                    await listen_messages(
                        kernel.handle_message,
                        control_queue,
                        set_ui_element_queue,
                        threaded_queue_reader,
                    )

                coro = run_control_loop()
                if loop_factory is not None:
                    asyncio.run(coro, loop_factory=loop_factory)
                else:
                    asyncio.run(coro)

            streams.close(use_fd_redirect)
