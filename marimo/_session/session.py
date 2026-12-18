# Copyright 2026 Marimo. All rights reserved.
"""Core Session class for managing client sessions.

Each session represents a single client connection with its own Python kernel
and websocket for bidirectional communication.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING
from uuid import uuid4

from marimo import _loggers
from marimo._config.manager import MarimoConfigManager, ScriptConfigReader
from marimo._core.ids import mint
from marimo._messaging.input import InputReply, deliver_reply
from marimo._messaging.notebook.document import NotebookDocument
from marimo._messaging.notification import (
    NotificationMessage,
)
from marimo._messaging.serde import (
    deserialize_kernel_message,
    serialize_kernel_message,
)
from marimo._messaging.types import KernelMessage
from marimo._runtime import commands
from marimo._runtime.commands import (
    AppMetadata,
    CreateNotebookCommand,
    ExecuteCellCommand,
    HTTPRequest,
    UpdateUIElementCommand,
)
from marimo._session.capabilities import consumer_can, required_capability
from marimo._session.consumer import SessionConsumer
from marimo._session.events import SessionEventBus
from marimo._session.extensions.extensions import (
    CacheMode,
    CachingExtension,
    HeartbeatExtension,
    LoggingExtension,
    NotificationListenerExtension,
    QueueExtension,
    ReplayExtension,
    SessionViewExtension,
)
from marimo._session.extensions.types import (
    ExtensionRegistry,
    SessionExtension,
)
from marimo._session.kernel_exit import classify_kernel_exit
from marimo._session.managers import (
    KernelManagerImpl,
    QueueManagerImpl,
)
from marimo._session.model import ConnectionState, SessionMode
from marimo._session.notebook import AppFileManager
from marimo._session.room import Room
from marimo._session.scratchpad import ScratchpadRuns
from marimo._session.startup import SessionStartup
from marimo._session.state.session_view import SessionView
from marimo._session.types import (
    KernelExitInfo,
    KernelManager,
    KernelState,
    QueueManager,
    Session,
)
from marimo._types.ids import ConsumerId, StableSessionId
from marimo._utils.repr import format_repr

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from marimo._environments.sandbox import NotebookSandbox
    from marimo._runtime.virtual_file import VirtualFileStorageType
    from marimo._session.app_host import AppHostContext
    from marimo._session.requests import InstantiateNotebookRequest

LOGGER = _loggers.marimo_logger()

_DEFAULT_TTL_SECONDS = 120

__all__ = ["Session", "SessionImpl"]


class SessionImpl(Session):
    """A client session.

    Each session has its own Python kernel, for editing and running the app,
    and its own websocket, for sending messages to the client.
    """

    @classmethod
    async def create(
        cls,
        *,
        initialization_id: str,
        session_consumer: SessionConsumer | None,
        startup: SessionStartup,
        mode: SessionMode,
        app_metadata: AppMetadata,
        app_file_manager: AppFileManager,
        config_manager: MarimoConfigManager,
        virtual_file_storage: VirtualFileStorageType | None,
        redirect_console_to_browser: bool,
        auto_instantiate: bool,
        ttl_seconds: int | None,
        extensions: list[SessionExtension] | None = None,
        sandbox: bool = False,
        app_host_context: AppHostContext | None = None,
        stable_id: StableSessionId | None = None,
    ) -> Session:
        """
        Create a new session.
        """
        # Inherit config from the session manager and override with any
        # script-level config. The reader is layered on as-is: snapshotting
        # its masked get_config() would turn runtime.dotenv into [] and that
        # empty list would then win the merge the kernel reads unmasked.
        config_manager = config_manager.with_partial(
            ScriptConfigReader(app_file_manager.path)
        )
        config = config_manager.get_config(hide_secrets=False)
        configured_venv = config.venv.path

        configs = app_file_manager.app.cell_manager.config_map()

        # Create kernel manager
        # AppHost path handles multi-app run mode (both sandbox and non-sandbox).
        queue_manager: QueueManager
        kernel_manager: KernelManager
        if app_host_context is not None and mode == SessionMode.RUN:
            from marimo._session.managers.app_host import (
                AppHostKernelManager,
                AppHostQueueManager,
            )

            file_path = app_file_manager.path
            if file_path is None:
                raise ValueError(
                    "App host isolation requires a file-backed notebook"
                )
            app_host = app_host_context.pool.get_or_create(file_path)
            queue_manager = AppHostQueueManager(
                app_host, app_host_context.session_id
            )
            kernel_manager = AppHostKernelManager(
                app_host=app_host,
                session_id=app_host_context.session_id,
                queue_manager=queue_manager,
                mode=mode,
                configs=configs,
                app_metadata=app_metadata,
                config_manager=config_manager,
                redirect_console_to_browser=redirect_console_to_browser,
            )
        elif sandbox or (mode == SessionMode.EDIT and configured_venv):
            # (AppHostPool is never created in edit mode)
            from marimo._ipc import QueueManager as IPCQueueManager
            from marimo._session.managers import (
                IPCKernelManagerImpl,
                IPCQueueManagerImpl,
            )

            ipc_queue_manager, connection_info = IPCQueueManager.create()
            queue_manager = IPCQueueManagerImpl.from_ipc(ipc_queue_manager)
            kernel_manager = IPCKernelManagerImpl(
                sandbox=sandbox,
                queue_manager=queue_manager,
                connection_info=connection_info,
                mode=mode,
                configs=configs,
                app_metadata=app_metadata,
                config_manager=config_manager,
                redirect_console_to_browser=redirect_console_to_browser,
                on_notification=startup.notify,
            )
        else:
            # Original kernel: Process for edit, Thread for run
            use_multiprocessing = mode == SessionMode.EDIT
            queue_manager = QueueManagerImpl(
                use_multiprocessing=use_multiprocessing
            )
            kernel_manager = KernelManagerImpl(
                queue_manager=queue_manager,
                mode=mode,
                configs=configs,
                app_metadata=app_metadata,
                config_manager=config_manager,
                virtual_file_storage=virtual_file_storage,
                redirect_console_to_browser=redirect_console_to_browser,
            )

        if mode == SessionMode.EDIT:
            cache_enabled = not auto_instantiate
            cache_mode = CacheMode.READ_WRITE
        else:
            cache_enabled = config_manager.get_config().runtime.serve_cached_sessions_in_apps
            cache_mode = CacheMode.READ

        extensions = [
            *(extensions or []),
            LoggingExtension(),
            HeartbeatExtension(),
            CachingExtension(
                enabled=cache_enabled,
                mode=cache_mode,
            ),
            NotificationListenerExtension(
                kernel_manager=kernel_manager, queue_manager=queue_manager
            ),
            QueueExtension(queue_manager=queue_manager),
            ReplayExtension(),
            SessionViewExtension(),
        ]

        try:
            await kernel_manager.start_kernel()
        except BaseException:
            queue_manager.close_queues()
            raise

        return cls(
            initialization_id=initialization_id,
            stable_id=stable_id,
            session_consumer=session_consumer,
            session_view=startup.view,
            kernel_manager=kernel_manager,
            app_file_manager=app_file_manager,
            config_manager=config_manager,
            ttl_seconds=ttl_seconds,
            extensions=extensions,
        )

    def __init__(
        self,
        initialization_id: str,
        session_consumer: SessionConsumer | None,
        session_view: SessionView,
        kernel_manager: KernelManager,
        app_file_manager: AppFileManager,
        config_manager: MarimoConfigManager,
        ttl_seconds: int | None,
        extensions: list[SessionExtension],
        stable_id: StableSessionId | None = None,
    ) -> None:
        """Initialize kernel and client connection to it."""
        # The notebook's creation key is used to find resumable sessions.
        self.initialization_id = initialization_id
        self._stable_id = (
            mint(StableSessionId, "sess") if stable_id is None else stable_id
        )
        self.app_file_manager = app_file_manager
        # Read configuration on each save to pick up later edits.
        self.app_file_manager.config_reader = config_manager
        self.room = Room()
        self.connection_generation = 0
        self._kernel_manager = kernel_manager
        self._instantiated = False
        self.ttl_seconds = (
            ttl_seconds if ttl_seconds is not None else _DEFAULT_TTL_SECONDS
        )
        self.session_view = session_view
        self.config_manager = config_manager
        self.extensions = ExtensionRegistry()
        self.scratchpad_runs = ScratchpadRuns()
        self.extensions.add(*extensions, self.scratchpad_runs)
        self.scratchpad_lock = asyncio.Lock()
        self._notebook_sandbox: NotebookSandbox | None = None

        self._bind_notebook_sandbox()
        self._event_bus = SessionEventBus()

        self._closed = False

        # Attach all extensions
        self._attach_extensions()
        # Connect the main consumer after attaching extensions,
        # to avoid calling on_attach on the main consumer twice.
        if session_consumer is not None:
            self.connect_consumer(session_consumer, main=True)

    @property
    def stable_id(self) -> StableSessionId:
        """Internal identity that survives reconnects and notebook renames."""
        return self._stable_id

    @property
    def document(self) -> NotebookDocument:
        """The notebook document this session reflects.

        Derived from `self.app_file_manager.app.cell_manager.document`
        rather than stored, so any code path that swaps the underlying
        `CellManager` or `app` (save round-trip, file-watch reload,
        export reload) is automatically picked up — no rebinding needed
        at the call sites. Read-only by design: the document's identity
        belongs to the cell manager.
        """
        return self.app_file_manager.app.cell_manager.document

    @property
    def notebook_sandbox(self) -> NotebookSandbox | None:
        """The retained sandbox binding used by this session, if any."""
        return self._notebook_sandbox

    @property
    def supports_scratchpad_cancellation(self) -> bool:
        from marimo._session.managers.ipc import IPCKernelManagerImpl

        manager = self._kernel_manager
        return (
            not isinstance(manager, IPCKernelManagerImpl)
            or manager.supports_scratchpad_cancellation
        )

    def _bind_notebook_sandbox(self) -> None:
        from marimo._config.settings import GLOBAL_SETTINGS
        from marimo._session.managers.ipc import IPCKernelManagerImpl

        if isinstance(self._kernel_manager, IPCKernelManagerImpl):
            self._notebook_sandbox = self._kernel_manager.notebook_sandbox
            return

        filename = self.app_file_manager.filename
        if GLOBAL_SETTINGS.SANDBOX_MODE != "single":
            return

        from marimo._environments.backends import current_backend
        from marimo._environments.sandbox import NotebookSandbox

        backend = current_backend()
        self._notebook_sandbox = NotebookSandbox.from_running_process(
            filename, backend
        )

    def _attach_extensions(self) -> None:
        """Attach all extensions to the session."""
        for extension in self.extensions:
            try:
                extension.on_attach(self, self._event_bus)
            except Exception as e:
                LOGGER.error(
                    "Error attaching extension %s: %s",
                    extension,
                    e,
                )
                continue

    def _detach_extensions(self) -> None:
        """Detach all extensions from the session."""
        for extension in self.extensions:
            try:
                extension.on_detach()
            except Exception as e:
                LOGGER.error(
                    "Error detaching extension %s: %s",
                    extension,
                    e,
                )
                continue

    @contextlib.contextmanager
    def scoped(
        self,
        extension: SessionExtension,
    ) -> Iterator[SessionExtension]:
        """Attach an extension for the duration of the context."""
        self.extensions.add(extension)
        extension.on_attach(self, self._event_bus)
        try:
            yield extension
        finally:
            extension.on_detach()
            if extension in self.extensions:
                self.extensions.remove(extension)

    async def rename_path(self, new_path: str) -> None:
        """Rename the path of the session."""
        old_path = self.app_file_manager.path
        self.app_file_manager.rename(new_path)
        if self._notebook_sandbox is not None:
            path = self.app_file_manager.path
            assert path is not None
            self._notebook_sandbox.rebind(path)
        await self._event_bus.emit_session_notebook_renamed(self, old_path)

    def try_interrupt(self) -> None:
        """Try to interrupt the kernel."""
        self._kernel_manager.interrupt_kernel()

    def kernel_state(self) -> KernelState:
        """Get the state of the kernel."""
        if self._kernel_manager.kernel_task is None:
            return KernelState.NOT_STARTED
        if self._kernel_manager.kernel_task.is_alive():
            return KernelState.RUNNING
        return KernelState.STOPPED

    def kernel_pid(self) -> int | None:
        """Get the PID of the kernel."""
        return self._kernel_manager.pid

    def kernel_exit_info(self) -> KernelExitInfo | None:
        """Describe how the kernel exited."""
        task = self._kernel_manager.kernel_task
        if task is None or task.is_alive():
            return None
        # `exitcode` is provided by multiprocessing.Process; threads don't
        # have one, so we treat absence as "unknown".
        exitcode = getattr(task, "exitcode", None)
        return classify_kernel_exit(exitcode)

    def put_control_request(
        self,
        request: commands.CommandMessage,
        from_consumer_id: ConsumerId | None,
        *,
        require_queue: bool = False,
    ) -> None:
        """Put a control request in the control queue.

        Drops requests from consumers that lack the capability the command
        requires. `from_consumer_id is None` denotes a system-originated
        request and is always allowed.
        """
        if not self._consumer_may_issue(request, from_consumer_id):
            LOGGER.warning(
                "Dropping %s from consumer %s: command requires %s capability",
                type(request).__name__,
                from_consumer_id,
                required_capability(type(request)).value,
            )
            return
        queue = self.extensions.get(QueueExtension) if require_queue else None
        if require_queue and (queue is None or self._closed):
            raise RuntimeError("The kernel queue is unavailable")
        self._event_bus.emit_received_command(
            self, request, from_consumer_id, required=queue
        )

    def _consumer_may_issue(
        self,
        request: commands.CommandMessage,
        from_consumer_id: ConsumerId | None,
    ) -> bool:
        if from_consumer_id is None:
            return True
        consumer = self.room.get_consumer(from_consumer_id)
        if consumer is None:
            # A stale or forged consumer id is not in the room: drop it rather
            # than fall back to read-tier, which `consumer_can` grants
            # unconditionally.
            return False
        return consumer_can(
            self.room.get_capabilities(consumer), type(request)
        )

    def reply_input(self, reply: InputReply) -> None:
        queue = self.extensions.get(QueueExtension)
        if queue is None or self._closed:
            raise RuntimeError("The session waiting for input has closed")
        deliver_reply(queue.queue_manager.input_queue, reply)
        self.session_view.add_stdin(reply.value, input_id=reply.input_id)

    def disconnect_consumer(self, session_consumer: SessionConsumer) -> None:
        """
        Stop the session consumer but keep the kernel running.

        This will disconnect the main session consumer,
        or a kiosk consumer.
        """
        self.room.remove_consumer(session_consumer)
        self.extensions.remove(session_consumer)

    def disconnect_main_consumer(self) -> None:
        """
        Disconnect the main session consumer if it connected.
        """
        if self.room.main_consumer is not None:
            self.disconnect_consumer(self.room.main_consumer)

    def connect_consumer(
        self, session_consumer: SessionConsumer, *, main: bool
    ) -> None:
        """
        Connect or resume the session with a new consumer.

        If its the main consumer and one already exists,
        an exception is raised.
        """
        # Consumers are also extensions, so we want to attach them to the session
        self.extensions.add(session_consumer)
        session_consumer.on_attach(self, self._event_bus)
        self.room.add_consumer(session_consumer, main=main)
        if main:
            self.connection_generation += 1

    def get_current_state(self) -> SessionView:
        """Return the current state of the session."""
        return self.session_view

    def connection_state(self) -> ConnectionState:
        """Return the connection state of the session."""
        if self._closed:
            return ConnectionState.CLOSED
        if self.room.main_consumer is None:
            return ConnectionState.ORPHANED
        return self.room.main_consumer.connection_state()

    def notify(
        self,
        operation: NotificationMessage | KernelMessage,
        from_consumer_id: ConsumerId | None,
    ) -> None:
        """Broadcast a notification to session consumers."""
        if isinstance(operation, bytes):
            notification = operation
            decoded = deserialize_kernel_message(operation)
        else:
            decoded = operation
            notification = serialize_kernel_message(operation)

        # Consumers must observe a view that already includes this notification.
        self._event_bus.emit_notification_sent(self, notification, decoded)
        self.room.broadcast(
            notification, decoded=decoded, except_consumer=from_consumer_id
        )

    def close(self, *, graceful: bool = False) -> None:
        """
        Close the session.

        This will close the session consumer, kernel, and all kiosk consumers.

        When `graceful` is True, wait for the kernel to flush pending work
        before killing it (see `KernelManager.close_kernel`).
        """
        if self._closed:
            return

        self._closed = True

        # Close extensions
        self._detach_extensions()
        # Close the room
        self.room.close()
        self._kernel_manager.close_kernel(graceful=graceful)
        if self._notebook_sandbox is not None:
            self._notebook_sandbox.close()

    def instantiate(
        self,
        request: InstantiateNotebookRequest,
        *,
        http_request: HTTPRequest | None,
        execution_requests: Sequence[ExecuteCellCommand] | None = None,
        require_queue: bool = False,
    ) -> None:
        """Initialize once per kernel.

        With `require_queue`, a queue failure leaves initialization retryable.
        """
        if self._instantiated:
            return
        app = self.app_file_manager.app

        if execution_requests is None:
            codes = request.codes or app.cell_manager.code_map()
            execution_requests = [
                ExecuteCellCommand(
                    cell_id=cell_id, code=code, request=http_request
                )
                for cell_id, code in codes.items()
            ]

        self.put_control_request(
            CreateNotebookCommand(
                execution_requests=tuple(execution_requests),
                cell_ids=(),
                set_ui_element_value_request=UpdateUIElementCommand(
                    object_ids=request.object_ids,
                    values=request.values,
                    token=str(uuid4()),
                    request=http_request,
                ),
                auto_run=request.auto_run,
                request=http_request,
            ),
            from_consumer_id=None,
            require_queue=require_queue,
        )

        self._instantiated = True

    def __repr__(self) -> str:
        return format_repr(
            self,
            {
                "connection_state": self.connection_state(),
                "room": self.room,
            },
        )
