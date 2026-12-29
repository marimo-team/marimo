# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from marimo._ast.app import AppKernelRunnerRegistry
from marimo._config.config_schema import MarimoConfig
from marimo._config.provenance import ConfigPath
from marimo._plugins.ui._core.ids import IDProvider, NoIDProviderException
from marimo._runtime.cell_lifecycle_registry import CellLifecycleRegistry
from marimo._runtime.context.types import (
    ExecutionContext,
    RuntimeContext,
    initialize_context,
)
from marimo._runtime.dataflow import DirectedGraph
from marimo._runtime.functions import FunctionRegistry
from marimo._runtime.params import CLIArgs, QueryParams
from marimo._session.model import SessionMode

if TYPE_CHECKING:
    from collections.abc import Iterator

    from marimo._ast.app import InternalApp
    from marimo._messaging.types import KernelStreams
    from marimo._runtime.runner.scheduler import CellBody, Scheduler
    from marimo._runtime.runtime import Kernel
    from marimo._runtime.state import State
    from marimo._runtime.virtual_file import VirtualFileStorageType
    from marimo._types.ids import CellId_t


@dataclass
class KernelRuntimeContext(RuntimeContext):
    """Encapsulates runtime state for a session."""

    # The kernel is _not_ owned by the context; don't teardown.
    _kernel: Kernel
    _session_mode: SessionMode
    # app that owns this context; None for top-level contexts
    _app: InternalApp | None = None
    _id_provider: IDProvider | None = None
    _execution_context: ExecutionContext | None = None
    _background_widget: ContextVar[
        tuple[ExecutionContext, IDProvider] | None
    ] = field(
        default_factory=lambda: ContextVar("background_widget", default=None)
    )
    # The scheduler whose run is executing right now. Set while that
    # scheduler's `async with` is open. Nested runs save and restore it, so
    # it always names the innermost run. The SIGINT handler reads it from
    # the context that is installed at that moment, so an embedded app's
    # child context routes SIGINT to its own run.
    _active_scheduler: Scheduler | None = None
    # The scheduler and the cell task whose body the current task is
    # executing. `None` in a lifecycle hook, between cells, and in a task
    # that a hook started. A task started inside a body inherits the value,
    # so the SIGINT handler can interrupt a child task that blocks and can
    # still find the cell task that the child belongs to.
    _running_cell_body: ContextVar[CellBody | None] = field(
        default_factory=lambda: ContextVar("running_cell_body", default=None)
    )

    @property
    def active_scheduler(self) -> Scheduler | None:
        return self._active_scheduler

    @property
    def graph(self) -> DirectedGraph:
        return self._kernel.graph

    @property
    def globals(self) -> dict[str, Any]:
        return self._kernel.globals

    @property
    def execution_context(self) -> ExecutionContext | None:
        if background := self._background_widget.get():
            return background[0]
        return self._execution_context

    @execution_context.setter
    def execution_context(
        self, execution_context: ExecutionContext | None
    ) -> None:
        self._execution_context = execution_context

    @property
    def marimo_config(self) -> MarimoConfig:
        return self._kernel.user_config

    @property
    def config_overrides(self) -> frozenset[ConfigPath]:
        return frozenset(self._kernel.config_overrides)

    @property
    def lazy(self) -> bool:
        return self._kernel.lazy()

    @property
    def cell_id(self) -> CellId_t | None:
        """Get the cell id of the currently executing cell, if any."""
        if self.execution_context is not None:
            return self.execution_context.cell_id
        return None

    @property
    def cli_args(self) -> CLIArgs:
        """Get the CLI args."""
        return self._kernel.cli_args

    @property
    def argv(self) -> list[str]:
        """The original argv the kernel was created with."""
        return self._kernel.argv

    @property
    def query_params(self) -> QueryParams:
        """Get the query params."""
        return self._kernel.query_params

    @property
    def session_mode(self) -> SessionMode:
        """Get the session mode."""
        return self._session_mode

    @contextmanager
    def provide_ui_ids(self, prefix: str) -> Iterator[None]:
        old_id_provider = self._id_provider
        try:
            self._id_provider = IDProvider(prefix)
            yield
        finally:
            self._id_provider = old_id_provider

    @contextmanager
    def background_widget(
        self, cell_id: CellId_t, prefix: str
    ) -> Iterator[None]:
        # Other cells can run while an asynchronous widget callback is suspended.
        token = self._background_widget.set(
            (
                ExecutionContext(cell_id=cell_id, setting_element_value=False),
                IDProvider(prefix),
            )
        )
        try:
            yield
        finally:
            self._background_widget.reset(token)

    def take_id(self) -> str:
        if background := self._background_widget.get():
            return background[1].take_id()
        if self._id_provider is None:
            raise NoIDProviderException
        return self._id_provider.take_id()

    def get_ui_initial_value(self, object_id: str) -> Any:
        return self._kernel.get_ui_initial_value(object_id)

    def register_state_update(self, state: State[Any]) -> None:
        return self._kernel.register_state_update(state)

    @contextmanager
    def with_cell_id(self, cell_id: CellId_t) -> Iterator[None]:
        old = self.execution_context
        try:
            if old is not None:
                setting_element_value = old.setting_element_value
            else:
                setting_element_value = False
            self.execution_context = ExecutionContext(
                cell_id=cell_id,
                setting_element_value=setting_element_value,
            )
            yield
        finally:
            self.execution_context = old

    @property
    def app(self) -> InternalApp:
        assert self._app is not None
        return self._app


def create_kernel_context(
    *,
    kernel: Kernel,
    streams: KernelStreams,
    virtual_file_storage: VirtualFileStorageType | None,
    mode: SessionMode,
    app: InternalApp | None = None,
    parent: KernelRuntimeContext | None = None,
) -> KernelRuntimeContext:
    from marimo._plugins.ui._core.models import WidgetModels
    from marimo._plugins.ui._core.registry import UIElementRegistry
    from marimo._runtime.state import StateRegistry
    from marimo._runtime.virtual_file import (
        InMemoryStorage,
        SharedMemoryStorage,
        VirtualFileRegistry,
        VirtualFileStorage,
    )
    from marimo._save.cache import CacheState
    from marimo._save.loaders import get_loader_key
    from marimo._save.signing_policy import get_signing_policy
    from marimo._save.stores import cache_store_is_untrusted, get_store

    # Storage is chosen explicitly by the caller. None means virtual files
    # are not supported; we still construct an (inert) InMemoryStorage so
    # the registry has a backend, but ctx.virtual_files_supported is False.
    storage: VirtualFileStorage = (
        SharedMemoryStorage()
        if virtual_file_storage == "shared_memory"
        else InMemoryStorage()
    )

    publisher = (
        streams.stream if kernel.app_metadata.publish_virtual_files else None
    )
    if parent is not None:
        publisher = parent.virtual_file_registry.publisher

    return KernelRuntimeContext(
        _kernel=kernel,
        _session_mode=mode,
        _app=app,
        ui_element_registry=UIElementRegistry(
            models=WidgetModels()
            if kernel.app_metadata.publish_widget_models and parent is None
            else None
        ),
        state_registry=StateRegistry(),
        function_registry=FunctionRegistry(),
        cache=CacheState(
            store=get_store(kernel.app_metadata.filename),
            store_from_untrusted_origin=cache_store_is_untrusted(
                kernel.app_metadata.filename
            ),
            # Resolved once for the session, from the kernel's effective config
            # so session/WASM-provided trust is honored. This runs before the
            # kernel loads any configured `.env`, which is what freezes the
            # signing identity to the inherited environment. An embedded child
            # context inherits the parent's policy rather than resolving a
            # second one, which by then would read a post-dotenv environment.
            signing_policy=(
                parent.cache.signing_policy
                if parent is not None
                else get_signing_policy(
                    kernel.app_metadata.filename, config=kernel.user_config
                )
            ),
            loader=(
                parent.cache.loader
                if parent is not None
                else get_loader_key(
                    kernel.app_metadata.filename, config=kernel.user_config
                )
            ),
        ),
        cell_lifecycle_registry=CellLifecycleRegistry(),
        app_kernel_runner_registry=(
            parent.app_kernel_runner_registry
            if parent is not None
            else AppKernelRunnerRegistry()
        ),
        virtual_file_registry=VirtualFileRegistry(
            storage=storage,
            publisher=publisher,
        ),
        virtual_files_supported=virtual_file_storage is not None,
        stream=streams.stream,
        stdout=streams.stdout,
        stderr=streams.stderr,
        children=[],
        parent=parent,
        filename=kernel.app_metadata.filename,
        app_config=kernel.app_metadata.app_config,
    )


def initialize_kernel_context(
    *,
    kernel: Kernel,
    streams: KernelStreams,
    virtual_file_storage: VirtualFileStorageType | None,
    mode: SessionMode,
) -> KernelRuntimeContext:
    """Initializes thread-local/session-specific context.

    Must be called exactly once for each client thread.
    """
    ctx = create_kernel_context(
        kernel=kernel,
        streams=streams,
        virtual_file_storage=virtual_file_storage,
        mode=mode,
    )
    initialize_context(runtime_context=ctx)
    return ctx
