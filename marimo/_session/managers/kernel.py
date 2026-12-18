# Copyright 2026 Marimo. All rights reserved.
"""Kernel manager implementation using multiprocessing Process or threading Thread."""

from __future__ import annotations

import os
import secrets
import sys
import threading
import time
from functools import partial
from multiprocessing import AuthenticationError, connection, get_context
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from marimo import _loggers
from marimo._config.config import parse_config
from marimo._config.settings import GLOBAL_SETTINGS
from marimo._messaging.types import KernelMessage
from marimo._runtime import commands, runtime
from marimo._session.model import SessionMode
from marimo._session.queue import ProcessLike
from marimo._session.types import KernelManager, QueueManager
from marimo._utils.print import print_
from marimo._utils.subprocess import (
    interrupt_kernel_process,
    try_kill_process_and_group,
)
from marimo._utils.typed_connection import TypedConnection

if TYPE_CHECKING:
    from collections.abc import Callable

    from marimo._ast.cell import CellConfig
    from marimo._config.manager import MarimoConfigManager
    from marimo._runtime.commands import AppMetadata
    from marimo._runtime.virtual_file import VirtualFileStorageType
    from marimo._types.ids import CellId_t

LOGGER = _loggers.marimo_logger()

_HANDSHAKE_TIMEOUT_SECONDS = 5
_PROFILE_FLUSH_TIMEOUT_SECONDS = 10.0


def _handshake(
    conn: connection.Connection, authkey: bytes, verified: threading.Event
) -> None:
    try:
        connection.deliver_challenge(conn, authkey)
        connection.answer_challenge(conn, authkey)
    except (AuthenticationError, EOFError, OSError):
        return
    verified.set()


def _accept_kernel(
    listener: connection.Listener, authkey: bytes
) -> connection.Connection:
    # Listener's own handshake has no timeout, so a peer that connects to
    # the port but never answers would block startup indefinitely.
    while True:
        conn = listener.accept()
        verified = threading.Event()
        thread = threading.Thread(
            target=_handshake, args=(conn, authkey, verified), daemon=True
        )
        thread.start()
        thread.join(timeout=_HANDSHAKE_TIMEOUT_SECONDS)
        if verified.is_set():
            return conn
        conn.close()


def _await_kernel_ready(
    read_conn: connection.Connection,
) -> connection.Connection:
    read_conn.recv_bytes()
    return read_conn


class KernelManagerImpl(KernelManager):
    """Kernel manager using multiprocessing Process or threading Thread.

    Uses Process for edit mode (allows SIGINT interrupts) and Thread for
    run mode (lower memory overhead).
    """

    def __init__(
        self,
        *,
        queue_manager: QueueManager,
        mode: SessionMode,
        configs: dict[CellId_t, CellConfig],
        app_metadata: AppMetadata,
        config_manager: MarimoConfigManager,
        virtual_file_storage: VirtualFileStorageType | None,
        redirect_console_to_browser: bool,
    ) -> None:
        self.kernel_task: ProcessLike | threading.Thread | None = None
        self.queue_manager = queue_manager
        self.mode = mode
        self.configs = configs
        self.app_metadata = app_metadata
        self.config_manager = config_manager
        self.redirect_console_to_browser = redirect_console_to_browser

        # Only used in edit mode
        self._read_conn: TypedConnection[KernelMessage] | None = None
        self._virtual_file_storage = virtual_file_storage

    supports_scratchpad_results = True

    @property
    def supports_scratchpad_cancellation(self) -> bool:
        return True

    async def start_kernel(self) -> None:
        # We use a process in edit mode so that we can interrupt the app
        # with a SIGINT; we don't mind the additional memory consumption,
        # since there's only one client session
        is_edit_mode = self.mode == SessionMode.EDIT
        resolved = self.config_manager.get_config_with_sources(
            hide_secrets=False
        )
        user_config = parse_config(resolved.config)
        listener: connection.Listener | None = None
        write_conn: connection.Connection | None = None
        connect: Callable[[], connection.Connection] | None = None
        if is_edit_mode:
            context = get_context("spawn")
            stream_target: connection.Connection | runtime.StreamSocket
            if sys.platform == "win32":
                # The server reads the stream with a selector event loop,
                # which on Windows can only watch sockets.
                authkey = secrets.token_bytes(32)
                listener = connection.Listener(family="AF_INET")
                stream_target = runtime.StreamSocket(listener.address, authkey)
                connect = partial(_accept_kernel, listener, authkey)
            else:
                # A pipe needs no extra port, so restricted sandboxes that
                # only allow the server's own port can still start kernels.
                read_conn, write_conn = context.Pipe(duplex=False)
                stream_target = write_conn
                connect = partial(_await_kernel_ready, read_conn)
            self.kernel_task = context.Process(
                target=runtime.launch_kernel,
                args=(
                    self.queue_manager.control_queue,
                    self.queue_manager.set_ui_element_queue,
                    self.queue_manager.completion_queue,
                    self.queue_manager.input_queue,
                    # stream queue unused
                    None,
                    stream_target,
                    is_edit_mode,
                    self.configs,
                    self.app_metadata,
                    user_config,
                    self._virtual_file_storage,
                    self.redirect_console_to_browser,
                    self.queue_manager.win32_interrupt_queue,
                    self.profile_path,
                    GLOBAL_SETTINGS.LOG_LEVEL,
                    # is_ipc
                    False,
                    # PID
                    os.getpid(),
                    resolved.override_paths,
                ),
                # The process can't be a daemon, because daemonic processes
                # can't create children
                # https://docs.python.org/3/library/multiprocessing.html#multiprocessing.Process.daemon
                daemon=False,
            )
        else:
            from marimo._output.formatters.formatters import (
                register_formatters,
            )

            # We use threads in run mode to minimize memory consumption;
            # launching a process would copy the entire program state,
            # which (as of writing) is around 150MB

            # We can't terminate threads, so we have to wait until they
            # naturally exit before cleaning up resources
            def launch_kernel_with_cleanup(
                *args: Any,
            ) -> None:
                runtime.launch_kernel(*args)

            # Install formatter import hooks once in the host process. Every
            # kernel thread shares them.
            register_formatters()

            if self.redirect_console_to_browser:
                from marimo._messaging.thread_local_streams import (
                    install_thread_local_proxies,
                )

                install_thread_local_proxies()

            assert self.queue_manager.stream_queue is not None
            # Make threads daemons so killing the server immediately brings
            # down all client sessions
            self.kernel_task = threading.Thread(
                target=launch_kernel_with_cleanup,
                args=(
                    self.queue_manager.control_queue,
                    self.queue_manager.set_ui_element_queue,
                    self.queue_manager.completion_queue,
                    self.queue_manager.input_queue,
                    self.queue_manager.stream_queue,
                    # IPC not used in run mode
                    None,
                    is_edit_mode,
                    self.configs,
                    self.app_metadata,
                    user_config,
                    self._virtual_file_storage,
                    self.redirect_console_to_browser,
                    # win32 interrupt queue
                    None,
                    # profile path
                    None,
                    # log level
                    GLOBAL_SETTINGS.LOG_LEVEL,
                    False,
                    None,
                    resolved.override_paths,
                ),
                # daemon threads can create child processes, unlike
                # daemon processes
                daemon=True,
            )

        self.kernel_task.start()  # type: ignore
        if write_conn is not None:
            # The kernel holds its own copy; closing ours lets the reader see
            # EOF once the kernel exits.
            write_conn.close()
        if connect is not None:
            # Neither accepting the kernel's socket nor waiting on its pipe has
            # a timeout. Run it on a helper thread so the main path can
            # watchdog kernel_task liveness; otherwise a child that dies
            # before connecting leaves us blocked forever.
            result: dict[str, Any] = {}
            connect_kernel = connect

            def _connect() -> None:
                try:
                    result["conn"] = connect_kernel()
                except Exception as e:
                    result["error"] = e

            connect_thread = threading.Thread(
                target=_connect, name="kernel-connect", daemon=True
            )
            connect_thread.start()
            while connect_thread.is_alive() and self.kernel_task.is_alive():  # type: ignore[attr-defined]
                connect_thread.join(timeout=0.5)
            if listener is not None:
                # Closing the listener unblocks accept() in the helper thread
                # so it can exit cleanly instead of leaking.
                listener.close()
            if "conn" not in result:
                connect_thread.join(timeout=1.0)
                if self.kernel_task.is_alive():  # type: ignore[attr-defined]
                    raise result["error"]
                raise RuntimeError(
                    "marimo kernel subprocess exited before "
                    "connecting (exitcode="
                    f"{getattr(self.kernel_task, 'exitcode', None)})"
                    "; check subprocess stderr for the cause"
                ) from result.get("error")
            self._read_conn = TypedConnection[KernelMessage].of(result["conn"])

    @property
    def pid(self) -> int | None:
        """Get the PID of the kernel."""
        if self.kernel_task is None:
            return None
        if isinstance(self.kernel_task, threading.Thread):
            return None
        return self.kernel_task.pid

    @property
    def profile_path(self) -> str | None:
        self._profile_path: str | None

        if hasattr(self, "_profile_path"):
            return self._profile_path

        profile_dir = GLOBAL_SETTINGS.PROFILE_DIR
        if profile_dir is not None:
            self._profile_path = os.path.join(
                profile_dir,
                (
                    os.path.basename(self.app_metadata.filename) + str(uuid4())
                    if self.app_metadata.filename is not None
                    else str(uuid4())
                ),
            )
        else:
            self._profile_path = None
        return self._profile_path

    def is_alive(self) -> bool:
        return self.kernel_task is not None and self.kernel_task.is_alive()

    def interrupt_kernel(self) -> None:
        if self.kernel_task is None:
            return

        if isinstance(self.kernel_task, threading.Thread):
            # no interruptions in run mode
            return

        if self.kernel_task.pid is not None and self.kernel_task.is_alive():
            interrupt_kernel_process(
                self.kernel_task.pid,
                self.queue_manager.win32_interrupt_queue,
            )

    def close_kernel(self, *, graceful: bool = False) -> None:
        assert self.kernel_task is not None, "kernel not started"

        if isinstance(self.kernel_task, threading.Thread):
            # in run mode
            if self.kernel_task.is_alive():
                # We don't join the kernel thread because we don't want to server
                # to block on it finishing
                self.queue_manager.put_control_request(
                    commands.StopKernelCommand()
                )
            return

        # Otherwise, we have something that is `ProcessLike`.
        # A graceful shutdown asks the kernel to stop cleanly so it can flush
        # pending work (cache writes, export manifest) before we kill it. The
        # join below is what makes this opt-in: it blocks the caller, and the
        # live server closes sessions on the event loop, which must not stall.
        profile_path = self.profile_path
        wants_clean_stop = graceful or profile_path is not None
        if wants_clean_stop and self.kernel_task.is_alive():
            self.queue_manager.put_control_request(
                commands.StopKernelCommand()
            )

        if profile_path is not None and self.kernel_task.is_alive():
            print_(f"\tWriting profile statistics to {profile_path} ...")
            # Poll for the profile because process exit can hang during cleanup.
            deadline = time.monotonic() + _PROFILE_FLUSH_TIMEOUT_SECONDS
            while time.monotonic() < deadline and self.kernel_task.is_alive():
                if os.path.exists(profile_path):
                    time.sleep(1)
                    break
                time.sleep(0.1)

        self.queue_manager.close_queues()
        # Give the kernel time for a clean shutdown (flush caches, etc.)
        if graceful and self.kernel_task.is_alive():
            self.kernel_task.join(timeout=5)
        try:
            try_kill_process_and_group(self.kernel_task)
        except ProcessLookupError:
            pass
        except Exception as e:
            LOGGER.warning(e)
        if self._read_conn is not None:
            self._read_conn.close()

    @property
    def kernel_connection(self) -> TypedConnection[KernelMessage]:
        assert self._read_conn is not None, "connection not started"
        return self._read_conn
