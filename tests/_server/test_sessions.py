# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import contextlib
import inspect
import os
import queue
import signal
import sys
import threading
import time
from functools import partial
from multiprocessing import connection, get_context
from multiprocessing.queues import Queue as MPQueue
from pathlib import Path
from textwrap import dedent
from typing import Any, NoReturn
from unittest.mock import MagicMock

import pytest

from marimo._ast.app import App, InternalApp
from marimo._ast.app_config import _AppConfig
from marimo._config.manager import (
    get_default_config_manager,
)
from marimo._messaging.errors import MarimoInterruptionError
from marimo._messaging.notification import (
    CellNotification,
    CompletedRunNotification,
    NotebookDocumentTransactionNotification,
    NotificationMessage,
)
from marimo._messaging.serde import deserialize_kernel_message
from marimo._messaging.types import KernelMessage
from marimo._runtime import runtime
from marimo._runtime.commands import (
    AppMetadata,
    CreateNotebookCommand,
    ExecuteCellCommand,
    ExecuteCellsCommand,
    SyncGraphCommand,
    UpdateUIElementCommand,
)
from marimo._server.session_manager import SessionManager
from marimo._server.utils import initialize_asyncio
from marimo._server.workspace import SingleFileWorkspace
from marimo._session import Session
from marimo._session.consumer import SessionConsumer
from marimo._session.events import SessionEventBus
from marimo._session.extensions.extensions import QueueExtension
from marimo._session.managers import (
    KernelManagerImpl,
    QueueManagerImpl,
)
from marimo._session.model import ConnectionState, SessionMode
from marimo._session.notebook import AppFileManager
from marimo._session.requests import InstantiateNotebookRequest
from marimo._session.session import (
    SessionImpl,
)
from marimo._session.startup import SessionStartup
from marimo._session.state.session_view import SessionView
from marimo._types.ids import ConsumerId, SessionId
from marimo._utils.marimo_path import MarimoPath

initialize_asyncio()


app_metadata = AppMetadata(
    query_params={"some_param": "some_value"},
    filename="test.py",
    cli_args={},
    argv=None,
    app_config=_AppConfig(),
)


class MockSessionConsumer(SessionConsumer):
    def __init__(self) -> None:
        self.notify_calls: list[NotificationMessage] = []

    def on_attach(self, session: Session, event_bus: SessionEventBus) -> None:
        pass

    def on_detach(self) -> None:
        pass

    @property
    def consumer_id(self) -> ConsumerId:
        return ConsumerId("test_consumer_id")

    def connection_state(self) -> ConnectionState:
        return ConnectionState.OPEN

    def notify(self, notification: KernelMessage) -> None:
        self.notify_calls.append(deserialize_kernel_message(notification))


session_id = SessionId("test")


def test_queue_manager() -> None:
    # Test with multiprocessing queues
    queue_manager_mp = QueueManagerImpl(use_multiprocessing=True)
    assert isinstance(queue_manager_mp.control_queue, MPQueue)
    assert isinstance(queue_manager_mp.completion_queue, MPQueue)
    assert isinstance(queue_manager_mp.input_queue, MPQueue)

    # Test with threading queues
    queue_manager_thread = QueueManagerImpl(use_multiprocessing=False)
    assert isinstance(queue_manager_thread.control_queue, queue.Queue)
    assert isinstance(queue_manager_thread.completion_queue, queue.Queue)
    assert isinstance(queue_manager_thread.input_queue, queue.Queue)


async def test_kernel_manager_run_mode() -> None:
    # Mock objects and data for testing
    queue_manager = QueueManagerImpl(use_multiprocessing=False)
    mode = SessionMode.RUN

    # Instantiate a KernelManager
    kernel_manager = KernelManagerImpl(
        queue_manager=queue_manager,
        mode=mode,
        configs={},
        app_metadata=app_metadata,
        config_manager=get_default_config_manager(current_path=None),
        virtual_file_storage="in_memory",
        redirect_console_to_browser=False,
    )

    await kernel_manager.start_kernel()

    # Assert startup
    assert kernel_manager.kernel_task is not None
    assert kernel_manager._read_conn is None
    assert kernel_manager.is_alive()

    kernel_manager.close_kernel()

    # Assert shutdown
    assert isinstance(kernel_manager.kernel_task, threading.Thread)
    kernel_manager.kernel_task.join()
    assert not kernel_manager.is_alive()
    assert queue_manager.input_queue.empty()
    assert queue_manager.control_queue.empty()


async def test_kernel_manager_edit_mode() -> None:
    # Mock objects and data for testing
    queue_manager = QueueManagerImpl(use_multiprocessing=True)
    mode = SessionMode.EDIT

    # Instantiate a KernelManager
    kernel_manager = KernelManagerImpl(
        queue_manager=queue_manager,
        mode=mode,
        configs={},
        app_metadata=app_metadata,
        config_manager=get_default_config_manager(current_path=None),
        virtual_file_storage="shared_memory",
        redirect_console_to_browser=False,
    )

    await kernel_manager.start_kernel()

    # Assert startup
    assert kernel_manager.kernel_task is not None
    assert kernel_manager._read_conn is not None
    assert kernel_manager.is_alive()

    kernel_manager.close_kernel()

    # Assert shutdown
    kernel_manager.kernel_task.join()
    assert not kernel_manager.is_alive()
    # these are known to be mp.Queue
    queue_manager.input_queue.join_thread()  # type: ignore
    queue_manager.control_queue.join_thread()  # type: ignore


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows streams over a loopback socket"
)
async def test_edit_kernel_streams_without_a_listening_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def no_listening(*_args: Any, **_kwargs: Any) -> NoReturn:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(connection, "Listener", no_listening)
    queue_manager = QueueManagerImpl(use_multiprocessing=True)
    kernel_manager = KernelManagerImpl(
        queue_manager=queue_manager,
        mode=SessionMode.EDIT,
        configs={},
        app_metadata=app_metadata,
        config_manager=get_default_config_manager(current_path=None),
        virtual_file_storage="shared_memory",
        redirect_console_to_browser=False,
    )
    await kernel_manager.start_kernel()
    # Startup must not return before the kernel can survive an interrupt.
    kernel_manager.interrupt_kernel()

    async def receive_message() -> NotificationMessage:
        while not kernel_manager.kernel_connection.poll():  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        return deserialize_kernel_message(
            kernel_manager.kernel_connection.recv()
        )

    async def completed_run() -> None:
        while not isinstance(
            await receive_message(), CompletedRunNotification
        ):
            pass

    try:
        queue_manager.put_control_request(
            CreateNotebookCommand(
                execution_requests=(
                    ExecuteCellCommand(cell_id="1", code="x = 1"),
                ),
                cell_ids=("1",),
                set_ui_element_value_request=UpdateUIElementCommand(
                    object_ids=[], values=[]
                ),
                auto_run=True,
            )
        )
        await asyncio.wait_for(completed_run(), timeout=30)

        queue_manager.put_control_request(
            ExecuteCellsCommand(
                execution_requests=[
                    ExecuteCellCommand(
                        cell_id="1", code="import os; os._exit(0)"
                    )
                ]
            )
        )
        with pytest.raises(EOFError):
            await asyncio.wait_for(completed_run(), timeout=30)
    finally:
        kernel_manager.close_kernel()


_INTERRUPT_DEADLINE_SECONDS = 30


def _stack_dump_setup(stack_dump: Path) -> str:
    """Cell code that lets the test ask a stuck kernel for its thread stacks.

    The dump goes to a file because the kernel redirects its own stderr.
    """
    if not hasattr(signal, "SIGUSR1"):
        return ""
    return inspect.cleandoc(f"""
        import faulthandler, signal
        _stack_dump = open({str(stack_dump)!r}, "w")
        faulthandler.register(
            signal.SIGUSR1, file=_stack_dump, all_threads=True
        )
    """)


class _InterruptTrace:
    """Timeline of what the test observed, reported if the deadline is missed."""

    def __init__(self) -> None:
        self._start = time.monotonic()
        self._events: list[str] = []

    def record(self, event: str) -> None:
        self._events.append(f"+{time.monotonic() - self._start:.3f}s {event}")

    def __str__(self) -> str:
        return "\n".join(self._events)


def _read_if_exists(path: Path) -> str:
    return path.read_text() if path.exists() else ""


async def _fail_missed_interrupt(
    kernel_manager: KernelManagerImpl,
    trace: _InterruptTrace,
    stage: str,
    stack_dump: Path,
) -> NoReturn:
    task = kernel_manager.kernel_task
    assert task is not None
    assert not isinstance(task, threading.Thread)
    alive = task.is_alive()
    stacks = ""
    if alive and task.pid is not None and hasattr(signal, "SIGUSR1"):
        os.kill(task.pid, signal.SIGUSR1)
        for _ in range(20):
            stacks = await asyncio.to_thread(_read_if_exists, stack_dump)
            if stacks:
                break
            await asyncio.sleep(0.1)
    pytest.fail(
        f"Kernel did not finish {stage} within "
        f"{_INTERRUPT_DEADLINE_SECONDS}s.\n"
        f"kernel alive: {alive}\n"
        f"observed by the test:\n{trace}\n"
        f"kernel thread stacks:\n{stacks or '<unavailable>'}",
        pytrace=False,
    )


@pytest.mark.parametrize("interrupt_during_write", [False, True])
async def test_kernel_manager_interrupt(
    interrupt_during_write: bool, tmp_path: Path
) -> None:
    trace = _InterruptTrace()
    stack_dump = tmp_path / "kernel_stacks.txt"
    queue_manager = QueueManagerImpl(use_multiprocessing=True)
    kernel_manager = KernelManagerImpl(
        queue_manager=queue_manager,
        mode=SessionMode.EDIT,
        configs={},
        app_metadata=app_metadata,
        config_manager=get_default_config_manager(current_path=None),
        virtual_file_storage="shared_memory",
        redirect_console_to_browser=False,
    )
    await kernel_manager.start_kernel()

    async def receive_message() -> NotificationMessage:
        # Keep waits cancellable instead of leaving recv() blocked in a thread.
        while not kernel_manager.kernel_connection.poll():  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        return deserialize_kernel_message(
            kernel_manager.kernel_connection.recv()
        )

    async def wait_until_ready() -> None:
        while True:
            message = await receive_message()
            assert not isinstance(message, CompletedRunNotification), (
                "Cell completed before becoming ready to interrupt"
            )
            if (
                isinstance(message, CellNotification)
                and message.output is not None
                and isinstance(message.output.data, str)
                and "ready-to-interrupt" in message.output.data
            ):
                return

    async def was_interrupted() -> bool:
        interrupted = False
        while True:
            message = await receive_message()
            trace.record(type(message).__name__)
            if isinstance(message, CompletedRunNotification):
                return interrupted
            if (
                not isinstance(message, CellNotification)
                or message.output is None
            ):
                continue
            output = message.output.data
            if isinstance(output, list) and any(
                isinstance(error, MarimoInterruptionError) for error in output
            ):
                trace.record("MarimoInterruptionError")
                interrupted = True

    async def wait_for_interrupt(stage: str) -> bool:
        try:
            return await asyncio.wait_for(
                was_interrupted(), timeout=_INTERRUPT_DEADLINE_SECONDS
            )
        except TimeoutError:
            await _fail_missed_interrupt(
                kernel_manager, trace, stage, stack_dump
            )

    code = inspect.cleandoc("""
        import marimo as mo
        mo.output.append("ready-to-interrupt")
        while True:
            pass
    """)
    if interrupt_during_write:
        # Deliver SIGINT while write() still owns the transport lock.
        code = inspect.cleandoc("""
            import _thread
            import marimo as mo
            from marimo._runtime.context import get_context

            _pipe = get_context().stream.pipe
            _send = _pipe.send

            def _send_and_interrupt(message):
                _send(message)
                if b"ready-to-interrupt" in message:
                    _pipe.send = _send
                    _thread.interrupt_main()

            _pipe.send = _send_and_interrupt
            mo.output.append("ready-to-interrupt")
        """)
    code = f"{_stack_dump_setup(stack_dump)}\n{code}"

    try:
        queue_manager.put_control_request(
            CreateNotebookCommand(
                execution_requests=(
                    ExecuteCellCommand(
                        cell_id="1",
                        code=code,
                    ),
                ),
                cell_ids=("1",),
                set_ui_element_value_request=UpdateUIElementCommand(
                    object_ids=[], values=[]
                ),
                auto_run=True,
            )
        )
        await asyncio.wait_for(wait_until_ready(), timeout=30)
        trace.record("ready-to-interrupt received")
        if not interrupt_during_write:
            trace.record("interrupt_kernel() called")
            kernel_manager.interrupt_kernel()
            trace.record("interrupt_kernel() returned")
        # Allow CI headroom for run cleanup as well as signal delivery.
        assert await wait_for_interrupt("the first interrupt")
        # A later interrupt must still work after the first handler raised.
        queue_manager.put_control_request(
            ExecuteCellsCommand(
                execution_requests=[
                    ExecuteCellCommand(
                        cell_id="1",
                        code="import _thread; _thread.interrupt_main()",
                    )
                ]
            )
        )
        trace.record("second interrupt requested")
        assert await wait_for_interrupt("the second interrupt")
    finally:
        kernel_manager.close_kernel()


def _launch_kernel_before_handlers(
    ready: Any, release: Any, *args: Any
) -> None:
    install = runtime._install_subprocess_handlers

    def paused_install(*args: Any) -> None:
        ready.set()
        assert release.wait(10)
        install(*args)

    runtime._install_subprocess_handlers = paused_install
    runtime.launch_kernel(*args)


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows queues interrupts"
)
async def test_an_interrupt_during_startup_leaves_the_kernel_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = get_context("spawn")
    ready, release = context.Event(), context.Event()
    monkeypatch.setattr(
        runtime,
        "launch_kernel",
        partial(_launch_kernel_before_handlers, ready, release),
    )
    queue_manager = QueueManagerImpl(use_multiprocessing=True)
    kernel_manager = KernelManagerImpl(
        queue_manager=queue_manager,
        mode=SessionMode.EDIT,
        configs={},
        app_metadata=app_metadata,
        config_manager=get_default_config_manager(current_path=None),
        virtual_file_storage="shared_memory",
        redirect_console_to_browser=False,
    )
    await kernel_manager.start_kernel()

    def completed_run() -> CompletedRunNotification:
        while True:
            message = deserialize_kernel_message(
                kernel_manager.kernel_connection.recv()
            )
            if isinstance(message, CompletedRunNotification):
                return message

    try:
        assert await asyncio.to_thread(ready.wait, 10)
        kernel_manager.interrupt_kernel()
        release.set()
        queue_manager.put_control_request(
            CreateNotebookCommand(
                execution_requests=(
                    ExecuteCellCommand(cell_id="1", code="x = 1"),
                ),
                cell_ids=("1",),
                set_ui_element_value_request=UpdateUIElementCommand(
                    object_ids=[], values=[]
                ),
                auto_run=True,
            )
        )
        completed = await asyncio.wait_for(
            asyncio.to_thread(completed_run), timeout=10
        )
        assert completed.outcome == "succeeded"
        assert kernel_manager.is_alive()
    finally:
        kernel_manager.close_kernel()


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="interrupts don't reach subprocesses on Windows",
)
async def test_kernel_manager_interrupt_reaches_subprocesses(
    tmp_path: Path,
) -> None:
    queue_manager = QueueManagerImpl(use_multiprocessing=True)
    kernel_manager = KernelManagerImpl(
        queue_manager=queue_manager,
        mode=SessionMode.EDIT,
        configs={},
        app_metadata=app_metadata,
        config_manager=get_default_config_manager(current_path=None),
        virtual_file_storage="shared_memory",
        redirect_console_to_browser=False,
    )

    await kernel_manager.start_kernel()
    assert kernel_manager.kernel_task is not None
    assert kernel_manager.is_alive()

    pid_file = tmp_path / "pids.txt"
    queue_manager.control_queue.put(
        CreateNotebookCommand(
            execution_requests=(
                ExecuteCellCommand(
                    cell_id="1",
                    code=inspect.cleandoc(
                        f"""
                        import os
                        import subprocess
                        child = subprocess.Popen(["sleep", "600"])
                        detached = subprocess.Popen(
                            ["sleep", "600"], start_new_session=True
                        )
                        with open("{pid_file}.tmp", 'w') as f:
                            f.write(str(child.pid) + " " + str(detached.pid))
                        os.replace("{pid_file}.tmp", "{pid_file}")
                        child.wait()
                        """
                    ),
                ),
            ),
            cell_ids=("1",),
            set_ui_element_value_request=UpdateUIElementCommand(
                object_ids=[], values=[]
            ),
            auto_run=True,
        )
    )

    # Wait for the cell to report the pids of the two subprocesses. The
    # cell moves the fully written file into place, so existence implies
    # complete contents.
    child_pid = detached_pid = -1
    deadline = time.time() + 30
    while time.time() < deadline:
        if pid_file.exists():
            child_pid, detached_pid = (
                int(pid) for pid in pid_file.read_text().split()
            )
            break
        await asyncio.sleep(0.1)

    def terminated(pid: int) -> bool:
        # An interrupted child of the kernel may linger as a zombie until
        # the kernel reaps it; gone and zombie both count as terminated.
        import psutil

        try:
            return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return True

    try:
        assert child_pid > 0
        assert detached_pid > 0
        kernel_manager.interrupt_kernel()

        deadline = time.time() + 10
        while time.time() < deadline and not terminated(child_pid):  # noqa: ASYNC110
            await asyncio.sleep(0.1)
        # The interrupt reaches subprocesses in the kernel's process group
        assert terminated(child_pid)
        # ... but spares subprocesses that detached into their own session
        assert not terminated(detached_pid)
        # ... and the kernel itself survives to serve future runs
        assert kernel_manager.is_alive()
    finally:
        for pid in (child_pid, detached_pid):
            if pid > 0:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
        kernel_manager.close_kernel()
        kernel_manager.kernel_task.join(timeout=5)
        assert not kernel_manager.is_alive()


session_id = SessionId("test_session_id")


async def test_session() -> None:
    session_consumer: Any = MagicMock()
    session_consumer.connection_state.return_value = ConnectionState.OPEN
    queue_manager = QueueManagerImpl(use_multiprocessing=False)
    kernel_manager = KernelManagerImpl(
        queue_manager=queue_manager,
        mode=SessionMode.RUN,
        configs={},
        app_metadata=app_metadata,
        config_manager=get_default_config_manager(current_path=None),
        virtual_file_storage="in_memory",
        redirect_console_to_browser=False,
    )

    await kernel_manager.start_kernel()

    # Instantiate a Session
    session = SessionImpl(
        session_view=SessionView(),
        initialization_id=session_id,
        session_consumer=session_consumer,
        kernel_manager=kernel_manager,
        app_file_manager=AppFileManager.from_app(InternalApp(App())),
        config_manager=get_default_config_manager(current_path=None),
        ttl_seconds=None,
        extensions=[],
    )

    # Assert startup
    assert session.room.main_consumer == session_consumer
    assert session._kernel_manager == kernel_manager
    assert session.supports_scratchpad_cancellation is True
    session_consumer.on_attach.assert_called_once()
    assert session_consumer.on_detach.call_count == 0
    assert session.connection_state() == ConnectionState.OPEN

    session.close()

    # Assert shutdown
    assert kernel_manager.kernel_task is not None
    kernel_manager.kernel_task.join()
    assert not kernel_manager.is_alive()
    assert queue_manager.input_queue.empty()
    assert queue_manager.control_queue.empty()
    session_consumer.on_attach.assert_called_once()
    session_consumer.on_detach.assert_called_once()
    assert session.connection_state() == ConnectionState.CLOSED


async def test_session_close_finishes_active_and_cancelled_scratchpads() -> (
    None
):
    from marimo._runtime.commands import CancelRunCommand
    from marimo._server.scratchpad import execute_scratchpad

    consumer = MagicMock()
    consumer.connection_state.return_value = ConnectionState.OPEN
    queue_manager = MagicMock()
    kernel_manager = MagicMock(spec=KernelManagerImpl)
    kernel_manager.supports_scratchpad_cancellation = True
    session = SessionImpl(
        session_view=SessionView(),
        initialization_id=session_id,
        session_consumer=consumer,
        kernel_manager=kernel_manager,
        app_file_manager=AppFileManager.from_app(InternalApp(App())),
        config_manager=get_default_config_manager(current_path=None),
        ttl_seconds=None,
        extensions=[QueueExtension(queue_manager)],
    )
    try:
        session.scratchpad_runs.track("queued", "pair")
        session.scratchpad_runs.cancel("queued", "response closed")
        queue_manager.put_control_request.assert_called_once_with(
            CancelRunCommand(run_id="queued")
        )
        assert "queued" in session.scratchpad_runs._runs
        async with execute_scratchpad(
            session, code="pass", caller="pair"
        ) as listener:
            asyncio.get_running_loop().call_soon(session.close)
            async with asyncio.timeout(2):
                events = [event async for event in listener.stream()]
            assert len(events) == 1
            assert "Session closed before execution finished" in events[0]
    finally:
        session.close()

    assert not session.scratchpad_lock.locked()
    assert session.connection_state() == ConnectionState.CLOSED
    assert not session.scratchpad_runs._runs


def test_sessions_for_same_file_have_distinct_stable_ids() -> None:
    sessions = [
        SessionImpl(
            session_view=SessionView(),
            initialization_id="notebook.py",
            session_consumer=MagicMock(),
            kernel_manager=MagicMock(spec=KernelManagerImpl),
            app_file_manager=AppFileManager.from_app(InternalApp(App())),
            config_manager=get_default_config_manager(current_path=None),
            ttl_seconds=None,
            extensions=[],
        )
        for _ in range(2)
    ]
    try:
        assert sessions[0].stable_id != sessions[1].stable_id
    finally:
        for session in sessions:
            session.close()


async def test_session_disconnect_reconnect() -> None:
    session_consumer: Any = MagicMock()
    session_consumer.connection_state.return_value = ConnectionState.OPEN
    queue_manager = QueueManagerImpl(use_multiprocessing=False)
    kernel_manager = KernelManagerImpl(
        queue_manager=queue_manager,
        mode=SessionMode.RUN,
        configs={},
        app_metadata=app_metadata,
        config_manager=get_default_config_manager(current_path=None),
        virtual_file_storage="in_memory",
        redirect_console_to_browser=False,
    )

    await kernel_manager.start_kernel()

    # Instantiate a Session
    session = SessionImpl(
        session_view=SessionView(),
        initialization_id=session_id,
        session_consumer=session_consumer,
        kernel_manager=kernel_manager,
        app_file_manager=AppFileManager.from_app(InternalApp(App())),
        config_manager=get_default_config_manager(current_path=None),
        ttl_seconds=None,
        extensions=[],
    )

    # Assert startup
    assert session.room.main_consumer == session_consumer
    session_consumer.on_attach.assert_called_once()
    assert session_consumer.on_detach.call_count == 0

    session.disconnect_consumer(session_consumer)

    # Assert shutdown of consumer
    assert session.room.main_consumer is None
    session_consumer.on_attach.assert_called_once()
    session_consumer.on_detach.assert_called_once()
    assert session.connection_state() == ConnectionState.ORPHANED

    # Reconnect
    new_session_consumer = MagicMock()
    session.connect_consumer(new_session_consumer, main=True)
    assert session.room.main_consumer == new_session_consumer
    new_session_consumer.on_attach.assert_called_once()
    assert new_session_consumer.on_detach.call_count == 0

    session.close()
    new_session_consumer.connection_state.return_value = ConnectionState.CLOSED

    # Assert shutdown
    assert kernel_manager.kernel_task is not None
    kernel_manager.kernel_task.join()
    assert not kernel_manager.is_alive()
    new_session_consumer.on_attach.assert_called_once()
    new_session_consumer.on_detach.assert_called_once()
    assert session.connection_state() == ConnectionState.CLOSED


async def test_session_with_kiosk_consumers() -> None:
    session_consumer: Any = MagicMock()
    session_consumer.connection_state.return_value = ConnectionState.OPEN
    queue_manager = QueueManagerImpl(use_multiprocessing=False)
    kernel_manager = KernelManagerImpl(
        queue_manager=queue_manager,
        mode=SessionMode.RUN,
        configs={},
        app_metadata=app_metadata,
        config_manager=get_default_config_manager(current_path=None),
        virtual_file_storage="in_memory",
        redirect_console_to_browser=False,
    )

    await kernel_manager.start_kernel()

    # Instantiate a Session
    session = SessionImpl(
        session_view=SessionView(),
        initialization_id=session_id,
        session_consumer=session_consumer,
        kernel_manager=kernel_manager,
        app_file_manager=AppFileManager.from_app(InternalApp(App())),
        config_manager=get_default_config_manager(current_path=None),
        ttl_seconds=None,
        extensions=[],
    )

    # Assert startup
    assert session.room.main_consumer == session_consumer
    assert session._kernel_manager == kernel_manager
    session_consumer.on_attach.assert_called_once()
    assert session_consumer.on_detach.call_count == 0
    assert session.connection_state() == ConnectionState.OPEN

    # Create a kiosk consumer
    kiosk_consumer: Any = MagicMock()
    kiosk_consumer.connection_state.return_value = ConnectionState.OPEN
    session.connect_consumer(kiosk_consumer, main=False)

    # Assert startup of kiosk consumer
    assert session.room.main_consumer != kiosk_consumer
    assert kiosk_consumer.consumer_id in session.room.consumers
    kiosk_consumer.on_attach.assert_called_once()
    assert kiosk_consumer.on_detach.call_count == 0
    assert session.connection_state() == ConnectionState.OPEN

    session.close()
    session_consumer.connection_state.return_value = ConnectionState.CLOSED
    kiosk_consumer.connection_state.return_value = ConnectionState.CLOSED

    # Assert shutdown
    assert kernel_manager.kernel_task is not None
    kernel_manager.kernel_task.join()
    assert not kernel_manager.is_alive()
    assert queue_manager.input_queue.empty()
    assert queue_manager.control_queue.empty()
    session_consumer.on_attach.assert_called_once()
    session_consumer.on_detach.assert_called_once()
    kiosk_consumer.on_attach.assert_called_once()
    kiosk_consumer.on_detach.assert_called_once()
    assert session.connection_state() == ConnectionState.CLOSED
    assert not session.room.consumers
    assert session.room.main_consumer is None


@pytest.mark.flaky(reruns=3)
async def test_session_manager_file_watching(tmp_path: Path) -> None:
    # Create a temporary file
    tmp_file = tmp_path / "test.py"
    # Write initial notebook content
    tmp_file.write_text(
        """import marimo
app = marimo.App()

@app.cell
def __():
    1
"""
    )
    file_key = str(tmp_file)

    class WatchingConsumer(MockSessionConsumer):
        def __init__(self) -> None:
            super().__init__()
            self.updated = asyncio.Event()

        def notify(self, notification: KernelMessage) -> None:
            super().notify(notification)
            if isinstance(
                self.notify_calls[-1], NotebookDocumentTransactionNotification
            ):
                self.updated.set()

    async def wait_for_updates(*consumers: WatchingConsumer) -> None:
        await asyncio.wait_for(
            asyncio.gather(
                *(consumer.updated.wait() for consumer in consumers)
            ),
            timeout=5,
        )
        for consumer in consumers:
            consumer.updated.clear()

    try:
        # Create a session manager with file watching enabled
        workspace = SingleFileWorkspace.from_path(MarimoPath(tmp_file))
        session_manager = SessionManager(
            workspace=workspace,
            mode=SessionMode.EDIT,
            quiet=True,
            include_code=True,
            lsp_server=MagicMock(),
            config_manager=get_default_config_manager(
                current_path=None
            ).with_overrides(
                {
                    "runtime": {
                        "watcher_on_save": "lazy",
                    }
                }
            ),
            cli_args={},
            argv=None,
            auth_token=None,
            redirect_console_to_browser=False,
            ttl_seconds=None,
            watch=True,
        )

        session_consumer = WatchingConsumer()

        # Create a session
        await session_manager.create_session(
            session_id=session_id,
            session_consumer=session_consumer,
            query_params={},
            file_key=file_key,
            auto_instantiate=False,
            main=True,
        )

        # Wait a loop to ensure the session is created
        await asyncio.sleep(0.2)

        tmp_file.write_text(
            """import marimo
app = marimo.App()

@app.cell
def __():
    2
"""
        )

        await wait_for_updates(session_consumer)

        # Check that a document transaction was sent with the new code
        tx_ops = [
            op
            for op in session_consumer.notify_calls
            if isinstance(op, NotebookDocumentTransactionNotification)
        ]
        assert len(tx_ops) >= 1

        # Create another session for the same file
        session_consumer2 = WatchingConsumer()
        await session_manager.create_session(
            session_id=SessionId("test2"),
            session_consumer=session_consumer2,
            query_params={},
            file_key=file_key,
            auto_instantiate=False,
            main=True,
        )

        # Modify the file again
        session_consumer.notify_calls.clear()
        session_consumer2.notify_calls.clear()
        tmp_file.write_text(
            """import marimo
app = marimo.App()

@app.cell
def __():
    3
"""
        )

        await wait_for_updates(session_consumer, session_consumer2)

        # Both sessions should receive the update
        update_ops = [
            op
            for op in session_consumer.notify_calls
            if isinstance(op, NotebookDocumentTransactionNotification)
        ]
        update_ops2 = [
            op
            for op in session_consumer2.notify_calls
            if isinstance(op, NotebookDocumentTransactionNotification)
        ]
        assert len(update_ops) >= 1
        assert len(update_ops2) >= 1

        # Close one session and verify the other still receives updates
        session_manager.close_session(session_id)
        session_consumer.notify_calls.clear()
        session_consumer2.notify_calls.clear()

        tmp_file.write_text(
            """import marimo
app = marimo.App()

@app.cell
def __():
    4
"""
        )

        await wait_for_updates(session_consumer2)

        # Only one session should receive the update
        update_ops2 = [
            op
            for op in session_consumer2.notify_calls
            if isinstance(op, NotebookDocumentTransactionNotification)
        ]
        assert len(update_ops2) >= 1
    finally:
        # Cleanup
        await session_manager.shutdown()


async def test_watch_mode_does_not_override_config(tmp_path: Path) -> None:
    """Test that watch mode does not override config settings."""
    # Create a temporary file
    tmp_file = tmp_path / "test_watch_mode_config_override.py"
    tmp_file.write_text("import marimo as mo")

    # Create a default config (autosave enabled by default)
    config_reader = get_default_config_manager(current_path=None)

    # Create a session manager with watch mode enabled
    workspace = SingleFileWorkspace.from_path(MarimoPath(str(tmp_file)))
    session_manager = SessionManager(
        workspace=workspace,
        mode=SessionMode.EDIT,
        quiet=True,
        include_code=True,
        lsp_server=MagicMock(),
        config_manager=config_reader,
        cli_args={},
        argv=None,
        auth_token=None,
        redirect_console_to_browser=False,
        ttl_seconds=None,
        watch=True,
    )

    session_manager_no_watch = SessionManager(
        workspace=workspace,
        mode=SessionMode.EDIT,
        quiet=True,
        include_code=True,
        lsp_server=MagicMock(),
        config_manager=config_reader,
        cli_args={},
        argv=None,
        auth_token=None,
        redirect_console_to_browser=False,
        ttl_seconds=None,
        watch=False,
    )

    try:
        # Verify that the config was not overridden for watch mode
        config = session_manager._config_manager.get_config()
        assert config.save.autosave == "after_delay"
        assert config.save.format_on_save is True

    finally:
        # Cleanup
        await session_manager.shutdown()
        await session_manager_no_watch.shutdown()


@pytest.mark.flaky(reruns=3)
async def test_watch_mode_with_watcher_on_save_autorun(tmp_path: Path) -> None:
    """Test that watch mode with autorun config auto-executes changed cells."""
    tmp_file = tmp_path / "test.py"
    tmp_file.write_text(
        dedent(
            """
        import marimo
        app = marimo.App()

        @app.cell
        def __():
            1
        """
        )
    )
    session_manager: SessionManager | None = None

    try:
        # Create a config with watcher_on_save set to autorun
        config_reader = get_default_config_manager(current_path=None)
        config_reader_autorun = config_reader.with_overrides(
            {
                "runtime": {
                    "watcher_on_save": "autorun",
                }
            }
        )

        # Create a session manager with file watching enabled
        workspace = SingleFileWorkspace.from_path(MarimoPath(str(tmp_file)))
        session_manager = SessionManager(
            workspace=workspace,
            mode=SessionMode.EDIT,
            quiet=True,
            include_code=True,
            lsp_server=MagicMock(),
            config_manager=config_reader_autorun,
            cli_args={},
            argv=None,
            auth_token=None,
            redirect_console_to_browser=False,
            ttl_seconds=None,
            watch=True,
        )

        # Create a mock session consumer
        session_consumer = MockSessionConsumer()

        # Create a session
        session = await session_manager.create_session(
            session_id=session_id,
            session_consumer=session_consumer,
            query_params={},
            file_key=str(tmp_file),
            auto_instantiate=False,
            main=True,
        )
        mock_session_view = MagicMock(spec=SessionView)
        session.session_view = mock_session_view

        # Wait for file watcher to be initialized by checking it exists
        for _ in range(20):
            await asyncio.sleep(0.05)
            if (
                hasattr(session_manager, "_file_watcher")
                and session_manager._file_watcher is not None
            ):
                break

        # Modify the file
        session_consumer.notify_calls.clear()
        tmp_file.write_text(
            dedent(
                """
            import marimo
            app = marimo.App()

            @app.cell
            def __():
                2
            """
            )
        )

        # Wait for the watcher to detect the change and send transaction
        tx_ops: list[NotebookDocumentTransactionNotification] = []
        for _ in range(20):
            await asyncio.sleep(0.1)
            tx_ops = [
                op
                for op in session_consumer.notify_calls
                if isinstance(op, NotebookDocumentTransactionNotification)
            ]
            if tx_ops:
                break

        # Check that a document transaction was sent (autorun)
        assert len(tx_ops) >= 1

        # Verify that cells were queued for execution
        assert session.session_view.add_control_request.called
        last_call = session.session_view.add_control_request.call_args[0][0]
        assert isinstance(last_call, SyncGraphCommand)

    finally:
        # Cleanup
        if session_manager:
            await session_manager.shutdown()


async def test_watch_mode_with_watcher_on_save_lazy(tmp_path: Path) -> None:
    """Test that watch mode with lazy config marks cells as stale without executing."""
    tmp_file = tmp_path / "test.py"
    tmp_file.write_text(
        dedent(
            """
        import marimo
        app = marimo.App()

        @app.cell
        def __():
            1
        """
        )
    )
    session_manager: SessionManager | None = None

    try:
        # Create a config with watcher_on_save set to lazy
        config_reader = get_default_config_manager(current_path=None)
        config_reader_lazy = config_reader.with_overrides(
            {
                "runtime": {
                    "watcher_on_save": "lazy",
                }
            }
        )

        # Create a session manager with file watching enabled
        workspace = SingleFileWorkspace.from_path(MarimoPath(str(tmp_file)))
        session_manager = SessionManager(
            workspace=workspace,
            mode=SessionMode.EDIT,
            quiet=True,
            include_code=True,
            lsp_server=MagicMock(),
            config_manager=config_reader_lazy,
            cli_args={},
            argv=None,
            auth_token=None,
            redirect_console_to_browser=False,
            ttl_seconds=None,
            watch=True,
        )

        # Create a mock session consumer
        session_consumer = MockSessionConsumer()

        # Create a session
        session = await session_manager.create_session(
            session_id=session_id,
            session_consumer=session_consumer,
            query_params={},
            file_key=str(tmp_file),
            auto_instantiate=False,
            main=True,
        )

        # Wait a bit for session to be ready
        for _ in range(16):
            await asyncio.sleep(0.1)
            if len(session_consumer.notify_calls) > 0:
                break

        # Modify the file
        session_consumer.notify_calls.clear()
        tmp_file.write_text(
            dedent(
                """
            import marimo
            app = marimo.App()

            @app.cell
            def __():
                2
            """
            )
        )

        # Wait for the watcher to detect the change
        for _ in range(16):
            await asyncio.sleep(0.1)
            if len(session_consumer.notify_calls) > 0:
                break

        # Check that a document transaction was sent (lazy mode)
        tx_ops = [
            op
            for op in session_consumer.notify_calls
            if isinstance(op, NotebookDocumentTransactionNotification)
        ]
        assert len(tx_ops) >= 1

    finally:
        # Cleanup
        if session_manager:
            await session_manager.shutdown()


async def test_session_manager_file_rename(tmp_path: Path) -> None:
    """Test that file renaming works correctly with file watching."""
    tmp_path1 = tmp_path / "notebook.py"
    tmp_path1.write_text(
        """import marimo
app = marimo.App()

@app.cell
def __():
    1
"""
    )

    new_path = tmp_path1.with_suffix(".1.py")

    try:
        # Create a session manager with file watching enabled
        workspace = SingleFileWorkspace.from_path(MarimoPath(str(tmp_path1)))
        session_manager = SessionManager(
            workspace=workspace,
            mode=SessionMode.EDIT,
            quiet=True,
            include_code=True,
            lsp_server=MagicMock(),
            config_manager=get_default_config_manager(current_path=None),
            cli_args={},
            argv=None,
            auth_token=None,
            redirect_console_to_browser=False,
            ttl_seconds=None,
            watch=True,
        )

        # Create a mock session consumer
        session_consumer = MockSessionConsumer()
        operations = session_consumer.notify_calls

        # Create a session
        await session_manager.create_session(
            session_id=session_id,
            session_consumer=session_consumer,
            query_params={},
            file_key=str(tmp_path1),
            auto_instantiate=False,
            main=True,
        )

        parent_file = tmp_path / "not_a_directory"
        parent_file.write_text("")
        success, error = await session_manager.rename_session(
            session_id, str(parent_file / "file.py")
        )
        assert not success
        assert error is not None
        assert "Failed to rename" in error

        # Try to rename with an invalid session
        success, error = await session_manager.rename_session(
            "nonexistent", str(new_path)
        )
        assert not success
        assert error is not None
        assert "Session not found" in error

        # Rename to the second file
        session = session_manager.get_session(session_id)
        assert session is not None
        stable_id = session.stable_id
        success, error = await session_manager.rename_session(
            session_id, str(new_path)
        )
        assert success
        assert error is None
        assert new_path.exists()
        assert (
            session_manager.get_session_by_file_key(str(new_path)) is session
        )
        assert session.stable_id == stable_id

        # Modify the new file
        operations.clear()
        new_path.write_text(
            """import marimo
app = marimo.App()

@app.cell
def __():
    2
"""
        )

        # Wait for the watcher to detect the change
        for _ in range(16):
            await asyncio.sleep(0.1)
            if len(operations) > 0:
                break

        # Check that a document transaction was sent with the new code
        tx_ops = [
            op
            for op in operations
            if isinstance(op, NotebookDocumentTransactionNotification)
        ]
        assert len(tx_ops) >= 1

    finally:
        # Cleanup
        await session_manager.shutdown()
        if new_path.exists():
            os.remove(new_path)
        if tmp_path1.exists():  # noqa: ASYNC240
            os.remove(tmp_path1)


async def test_session_with_script_config_overrides(
    tmp_path: Path,
) -> None:
    session_consumer = MagicMock()
    session_consumer.connection_state.return_value = ConnectionState.OPEN

    # Create a temporary file with script config
    tmp_file = tmp_path / "test_script_config.py"
    tmp_file.write_text(
        dedent(
            """
        # /// script
        # [tool.marimo.formatting]
        # line_length = 999
        # ///
        """
        )
    )

    # Create app file manager with the temp file
    app_file_manager = AppFileManager(filename=str(tmp_file))

    # Create session with the file that has script config
    startup = SessionStartup()
    session = await SessionImpl.create(
        startup=startup,
        initialization_id="test_id",
        session_consumer=session_consumer,
        mode=SessionMode.RUN,
        app_metadata=app_metadata,
        app_file_manager=app_file_manager,
        config_manager=get_default_config_manager(current_path=None),
        virtual_file_storage="in_memory",
        redirect_console_to_browser=False,
        ttl_seconds=None,
        auto_instantiate=True,
    )

    assert session.session_view is startup.view

    # Verify that the session's config is affected by the script config
    assert session.config_manager.get_config().formatting.line_length == 999
    assert (
        session._kernel_manager.config_manager.get_config().formatting.line_length
        == 999
    )

    # Cleanup
    session.close()


@pytest.mark.requires("zmq")
@pytest.mark.parametrize("backend", ["uv", "pixi"])
@pytest.mark.parametrize("config_source", ["script", "project"])
@pytest.mark.parametrize("existing_venv", [False, True])
async def test_sandbox_ignores_configured_venv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    backend: str,
    config_source: str,
    existing_venv: bool,
) -> None:
    from marimo._config.settings import GLOBAL_SETTINGS
    from marimo._environments.environment import Environment, ProcessPlan
    from marimo._environments.sandbox import BackendAdapter, NotebookSandbox

    monkeypatch.chdir(tmp_path)
    venv_path = Path(sys.prefix) if existing_venv else tmp_path / "missing"
    config = (
        f"[tool.marimo.venv]\npath = {venv_path.as_posix()!r}\n"
        "writable = false\n"
    )
    if config_source == "project":
        (tmp_path / "pyproject.toml").write_text(config)
    header = "# /// script\n# dependencies = []\n"
    if config_source == "script":
        header += "".join(f"# {line}\n" for line in config.splitlines())
    notebook = tmp_path / "notebook.py"
    notebook.write_text(header + "# ///\n")
    monkeypatch.setattr(GLOBAL_SETTINGS, "SANDBOX_BACKEND", backend)

    environment = Environment(sys.executable, sys.prefix, "unchanged")
    adapter = MagicMock(spec=BackendAdapter)
    adapter.name = backend
    adapter.sync_async.return_value = environment
    adapter.launch.return_value = ProcessPlan(
        (sys.executable, "-m", "marimo._ipc.launch_kernel"), os.environ.copy()
    )
    monkeypatch.setattr(
        "marimo._environments.backends.adapter_for", lambda *_: adapter
    )

    session = await SessionImpl.create(
        initialization_id=str(notebook),
        startup=SessionStartup(),
        session_consumer=None,
        mode=SessionMode.EDIT,
        app_metadata=AppMetadata(
            query_params={},
            filename=str(notebook),
            cli_args={},
            app_config=_AppConfig(),
        ),
        app_file_manager=AppFileManager(filename=str(notebook)),
        config_manager=get_default_config_manager(current_path=str(tmp_path)),
        virtual_file_storage=None,
        redirect_console_to_browser=False,
        ttl_seconds=None,
        auto_instantiate=False,
        sandbox=True,
    )
    try:
        assert session._kernel_manager.is_alive()
        sandbox = session.notebook_sandbox
        assert isinstance(sandbox, NotebookSandbox)
        assert sandbox.backend == backend
        assert sandbox.environment == environment
        adapter.sync_async.assert_awaited_once()
        assert "ignoring [tool.marimo.venv]" in capsys.readouterr().err
        assert (
            session.config_manager.get_config().to_dict()["venv"]["path"]
            == venv_path.as_posix()
        )
    finally:
        session.close()


@pytest.mark.requires("zmq")
async def test_configured_venv_launches_editor_kernel_without_sandbox(
    tmp_path: Path,
) -> None:
    from marimo._session.managers.ipc import IPCKernelManagerImpl

    notebook = tmp_path / "notebook.py"
    notebook.write_text(
        "# /// script\n# [tool.marimo.venv]\n"
        f"# path = {str(Path(sys.prefix).as_posix())!r}\n# ///\n"
    )
    session = await SessionImpl.create(
        initialization_id=str(notebook),
        startup=SessionStartup(),
        session_consumer=None,
        mode=SessionMode.EDIT,
        app_metadata=AppMetadata(
            query_params={},
            filename=str(notebook),
            cli_args={},
            app_config=_AppConfig(),
        ),
        app_file_manager=AppFileManager(filename=str(notebook)),
        config_manager=get_default_config_manager(current_path=str(tmp_path)),
        virtual_file_storage=None,
        redirect_console_to_browser=False,
        ttl_seconds=None,
        auto_instantiate=False,
        sandbox=False,
    )
    try:
        manager = session._kernel_manager
        assert isinstance(manager, IPCKernelManagerImpl)
        assert manager.is_alive()
        assert manager.venv_python is not None
        assert Path(manager.venv_python).parent.parent == Path(sys.prefix)
        assert session.notebook_sandbox is None
    finally:
        session.close()


@pytest.mark.requires("zmq")
async def test_sandbox_auto_honors_configured_venv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from marimo._config.settings import GLOBAL_SETTINGS
    from marimo._session.managers.ipc import IPCKernelManagerImpl

    monkeypatch.setattr(GLOBAL_SETTINGS, "SANDBOX_AUTO", True)
    notebook = tmp_path / "notebook.py"
    notebook.write_text(
        "# /// script\n# [tool.marimo.venv]\n"
        f"# path = {str(Path(sys.prefix).as_posix())!r}\n# ///\n"
    )
    session = await SessionImpl.create(
        initialization_id=str(notebook),
        startup=SessionStartup(),
        session_consumer=None,
        mode=SessionMode.EDIT,
        app_metadata=AppMetadata(
            query_params={},
            filename=str(notebook),
            cli_args={},
            app_config=_AppConfig(),
        ),
        app_file_manager=AppFileManager(filename=str(notebook)),
        config_manager=get_default_config_manager(current_path=str(tmp_path)),
        virtual_file_storage=None,
        redirect_console_to_browser=False,
        ttl_seconds=None,
        auto_instantiate=False,
        sandbox=True,
    )
    try:
        manager = session._kernel_manager
        assert isinstance(manager, IPCKernelManagerImpl)
        assert manager.is_alive()
        assert manager.venv_python is not None
        assert Path(manager.venv_python).parent.parent == Path(sys.prefix)
        assert session.notebook_sandbox is None
        assert "ignoring [tool.marimo.venv]" not in capsys.readouterr().err
    finally:
        session.close()


@pytest.mark.requires("zmq")
@pytest.mark.parametrize(
    ("manifest", "expected"),
    [
        ("# [tool.pixi.workspace]\n# channels = ['conda-forge']\n", "pixi"),
        ("", "uv"),
    ],
)
async def test_sandbox_auto_picks_backend_from_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    manifest: str,
    expected: str,
) -> None:
    from marimo._config.settings import GLOBAL_SETTINGS
    from marimo._environments.environment import Environment, ProcessPlan
    from marimo._environments.sandbox import BackendAdapter, NotebookSandbox

    monkeypatch.setattr(GLOBAL_SETTINGS, "SANDBOX_AUTO", True)
    monkeypatch.setattr(GLOBAL_SETTINGS, "SANDBOX_BACKEND", "uv")
    notebook = tmp_path / "notebook.py"
    notebook.write_text(
        "# /// script\n# dependencies = []\n" + manifest + "# ///\n"
    )

    environment = Environment(sys.executable, sys.prefix, "unchanged")
    adapter = MagicMock(spec=BackendAdapter)
    # NB. NotebookSandbox rejects an adapter whose name differs from the
    # resolved backend, so a wrong resolution fails here, not silently.
    adapter.name = expected
    adapter.sync_async.return_value = environment
    adapter.launch.return_value = ProcessPlan(
        (sys.executable, "-m", "marimo._ipc.launch_kernel"), os.environ.copy()
    )
    monkeypatch.setattr(
        "marimo._environments.backends.adapter_for", lambda *_: adapter
    )

    session = await SessionImpl.create(
        initialization_id=str(notebook),
        startup=SessionStartup(),
        session_consumer=None,
        mode=SessionMode.EDIT,
        app_metadata=AppMetadata(
            query_params={},
            filename=str(notebook),
            cli_args={},
            app_config=_AppConfig(),
        ),
        app_file_manager=AppFileManager(filename=str(notebook)),
        config_manager=get_default_config_manager(current_path=str(tmp_path)),
        virtual_file_storage=None,
        redirect_console_to_browser=False,
        ttl_seconds=None,
        auto_instantiate=False,
        sandbox=True,
    )
    try:
        sandbox = session.notebook_sandbox
        assert isinstance(sandbox, NotebookSandbox)
        assert sandbox.backend == expected
    finally:
        session.close()


async def test_session_script_dotenv_reaches_the_kernel_config(
    tmp_path: Path,
) -> None:
    # The kernel needs the configured dotenv paths even though they are
    # omitted from the configuration exposed to the frontend.
    session_consumer = MagicMock()
    session_consumer.connection_state.return_value = ConnectionState.OPEN
    tmp_file = tmp_path / "nb.py"
    tmp_file.write_text(
        dedent(
            """
        # /// script
        # [tool.marimo.runtime]
        # dotenv = [".env", ".env.local"]
        # ///
        """
        )
    )
    session = await SessionImpl.create(
        startup=SessionStartup(),
        initialization_id="test_id",
        session_consumer=session_consumer,
        mode=SessionMode.RUN,
        app_metadata=app_metadata,
        app_file_manager=AppFileManager(filename=str(tmp_file)),
        config_manager=get_default_config_manager(current_path=str(tmp_file)),
        virtual_file_storage="in_memory",
        redirect_console_to_browser=False,
        ttl_seconds=None,
        auto_instantiate=True,
    )
    try:
        kernel_config = session._kernel_manager.config_manager.get_config(
            hide_secrets=False
        )
        assert kernel_config.runtime.dotenv == [
            str(tmp_path / ".env"),
            str(tmp_path / ".env.local"),
        ]
        masked = session.config_manager.get_config()
        assert "dotenv" not in masked.runtime.to_dict()
    finally:
        session.close()


async def test_caching_extension_respects_mode_and_config() -> None:
    """Test caching enablement and mode across edit/run sessions."""
    from marimo._session.extensions.extensions import (
        CacheMode,
        CachingExtension,
    )

    session_consumer = MagicMock()
    session_consumer.connection_state.return_value = ConnectionState.OPEN

    async def create_session(
        mode: SessionMode,
        auto_instantiate: bool,
        *,
        serve_cached_sessions_in_apps: bool | None = None,
    ) -> Session:
        config_manager = get_default_config_manager(current_path=None)
        if serve_cached_sessions_in_apps is not None:
            config_manager = config_manager.with_overrides(
                {
                    "runtime": {
                        "serve_cached_sessions_in_apps": serve_cached_sessions_in_apps
                    }
                }
            )
        return await SessionImpl.create(
            startup=SessionStartup(),
            initialization_id="test_session",
            session_consumer=session_consumer,
            mode=mode,
            app_metadata=app_metadata,
            app_file_manager=AppFileManager.from_app(InternalApp(App())),
            config_manager=config_manager,
            virtual_file_storage="shared_memory"
            if mode == SessionMode.EDIT
            else "in_memory",
            redirect_console_to_browser=False,
            ttl_seconds=None,
            auto_instantiate=auto_instantiate,
        )

    def find_caching_extension(session: Session) -> CachingExtension:
        extension = [
            ext
            for ext in session.extensions
            if isinstance(ext, CachingExtension)
        ]
        assert len(extension) == 1
        return extension[0]

    # Test 1: EDIT mode with auto_instantiate=False -> caching enabled/read-write
    session_edit = await create_session(SessionMode.EDIT, False)

    # Find the CachingExtension
    caching_extension_edit = find_caching_extension(session_edit)
    assert caching_extension_edit.enabled is True
    assert caching_extension_edit.mode is CacheMode.READ_WRITE

    # Test 2: EDIT mode with auto_instantiate=True -> caching disabled
    session_edit_disabled = await create_session(SessionMode.EDIT, True)
    caching_extension_edit_disabled = find_caching_extension(
        session_edit_disabled
    )
    assert caching_extension_edit_disabled.enabled is False
    assert caching_extension_edit_disabled.mode is CacheMode.READ_WRITE

    # Test 3: RUN mode with config disabled -> caching disabled/read-only
    session_run_disabled = await create_session(
        SessionMode.RUN, True, serve_cached_sessions_in_apps=False
    )

    # Find the CachingExtension
    caching_extension_run_disabled = find_caching_extension(
        session_run_disabled
    )
    assert caching_extension_run_disabled.enabled is False
    assert caching_extension_run_disabled.mode is CacheMode.READ

    # Test 4: RUN mode with config enabled -> caching enabled/read-only
    session_run_enabled = await create_session(
        SessionMode.RUN, True, serve_cached_sessions_in_apps=True
    )
    caching_extension_run_enabled = find_caching_extension(session_run_enabled)
    assert caching_extension_run_enabled.enabled is True
    assert caching_extension_run_enabled.mode is CacheMode.READ

    # Cleanup
    session_edit.close()
    session_edit_disabled.close()
    session_run_disabled.close()
    session_run_enabled.close()


@pytest.mark.parametrize("override", [None, 60])
async def test_session_script_stays_below_environment_and_explicit_overrides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    override: int | None,
) -> None:
    from marimo._config.manager import UserConfigStore

    config_path = tmp_path / "marimo.toml"
    config_path.write_text("")
    monkeypatch.setattr(
        UserConfigStore, "get_config_path", lambda _: str(config_path)
    )
    monkeypatch.setenv("MARIMO_RUNTIME_SQL_DEFAULT_LIMIT", "45")
    notebook = tmp_path / "app.py"
    notebook.write_text(
        "# /// script\n# [tool.marimo.runtime]\n# sql_default_limit = 25\n# ///\nimport marimo\napp = marimo.App()\n"
    )
    manager = get_default_config_manager(current_path=str(tmp_path))
    if override is not None:
        manager = manager.with_overrides(
            {"runtime": {"sql_default_limit": override}}
        )
    session = await SessionImpl.create(
        startup=SessionStartup(),
        initialization_id="test_id",
        session_consumer=None,
        mode=SessionMode.RUN,
        app_metadata=app_metadata,
        app_file_manager=AppFileManager(filename=str(notebook)),
        config_manager=manager,
        virtual_file_storage="in_memory",
        redirect_console_to_browser=False,
        ttl_seconds=None,
        auto_instantiate=False,
    )
    try:
        assert (
            session._kernel_manager.config_manager.get_config().runtime.sql_default_limit
            == (override if override is not None else 45)
        )
    finally:
        session.close()


@pytest.mark.parametrize("fail_first", [False, True])
async def test_session_instantiates_only_once_per_kernel(
    fail_first: bool,
) -> None:
    request = InstantiateNotebookRequest(
        object_ids=[], values=[], auto_run=False
    )
    for _ in range(2):
        queue_manager = MagicMock(spec=QueueManagerImpl)
        session = SessionImpl(
            session_view=SessionView(),
            initialization_id="notebook.py",
            session_consumer=MagicMock(),
            kernel_manager=MagicMock(spec=KernelManagerImpl),
            app_file_manager=AppFileManager.from_app(InternalApp(App())),
            config_manager=get_default_config_manager(current_path=None),
            ttl_seconds=None,
            extensions=[QueueExtension(queue_manager)],
        )
        submit = queue_manager.put_control_request
        try:
            if fail_first:
                submit.side_effect = RuntimeError("submission failed")
                with pytest.raises(RuntimeError, match="submission failed"):
                    session.instantiate(request, http_request=None)
                submit.side_effect = None
                submit.reset_mock()
            for _ in range(10):
                session.instantiate(request, http_request=None)
            submit.assert_called_once()
            assert isinstance(submit.call_args.args[0], CreateNotebookCommand)
        finally:
            session.close()
