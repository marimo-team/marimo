# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import multiprocessing
import os
import signal
import subprocess
import sys
import time
from multiprocessing.process import BaseProcess
from textwrap import dedent
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from marimo._ast.app_config import _AppConfig
from marimo._config.manager import get_default_config_manager
from marimo._runtime.commands import (
    AppMetadata,
    ExecuteScratchpadCommand,
    StopKernelCommand,
)
from marimo._session.managers import KernelManagerImpl, QueueManagerImpl
from marimo._session.model import SessionMode
from marimo._utils.subprocess import try_kill_process_and_group

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from marimo._session.types import QueueManager


def _is_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX only")
def test_try_kill_process_and_group_kills_grandchild() -> None:
    """SIGTERM must propagate to the full process group, not just the leader.

    Spawns `bash` in its own session (setsid) so it becomes a new process
    group leader, then forks a grandchild `sleep 60`. Verifies that
    `try_kill_process_and_group` on the bash parent also kills the
    grandchild — the property PR #9257 introduced.
    """
    p = subprocess.Popen(
        ["bash", "-c", "sleep 60 & echo $!; exec 1>/dev/null; wait"],
        start_new_session=True,
        stdout=subprocess.PIPE,
    )
    assert p.stdout is not None
    grandchild_pid = int(p.stdout.readline().strip())
    try:
        try_kill_process_and_group(p)
        p.wait(timeout=5)

        # The grandchild is reparented to init once bash exits; `kill(pid, 0)`
        # can briefly return success during the OS teardown window, so poll
        # with a generous ceiling we never actually approach in practice.
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and _is_alive(grandchild_pid):
            time.sleep(0.001)
        assert not _is_alive(grandchild_pid), (
            f"grandchild {grandchild_pid} survived process-group kill"
        )
    finally:
        if p.poll() is None:
            p.kill()
            p.wait(timeout=5)
        if _is_alive(grandchild_pid):
            try:
                os.kill(grandchild_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_close_kernel_calls_try_kill_process_and_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """KernelManagerImpl.close_kernel must route shutdown through
    try_kill_process_and_group so user-spawned subprocesses are reaped."""
    captured: list[object] = []
    monkeypatch.setattr(
        "marimo._session.managers.kernel.try_kill_process_and_group",
        captured.append,
    )

    queue_manager = Mock()
    queue_manager.win32_interrupt_queue = None

    manager = KernelManagerImpl(
        queue_manager=queue_manager,
        mode=SessionMode.EDIT,
        configs={},
        app_metadata=AppMetadata(
            query_params={},
            filename="test.py",
            cli_args={},
            argv=None,
            app_config=_AppConfig(),
        ),
        config_manager=get_default_config_manager(current_path=None),
        virtual_file_storage="shared_memory",
        redirect_console_to_browser=False,
    )

    fake_task = Mock(spec=multiprocessing.Process)
    fake_task.is_alive.return_value = False
    manager.kernel_task = fake_task

    manager.close_kernel()

    assert captured == [fake_task]
    queue_manager.close_queues.assert_called_once()


def _make_manager(queue_manager: QueueManager) -> KernelManagerImpl:
    return KernelManagerImpl(
        queue_manager=queue_manager,
        mode=SessionMode.EDIT,
        configs={},
        app_metadata=AppMetadata(
            query_params={},
            filename="test.py",
            cli_args={},
            argv=None,
            app_config=_AppConfig(),
        ),
        config_manager=get_default_config_manager(current_path=None),
        virtual_file_storage="shared_memory",
        redirect_console_to_browser=False,
    )


@pytest.fixture
async def edit_kernel() -> AsyncIterator[tuple[QueueManagerImpl, BaseProcess]]:
    queues = QueueManagerImpl(use_multiprocessing=True)
    manager = _make_manager(queues)
    await manager.start_kernel()
    process = manager.kernel_task
    assert isinstance(process, BaseProcess)
    try:
        yield queues, process
    finally:
        if process.is_alive():
            process.kill()
            await asyncio.to_thread(process.join, timeout=5)
        manager.close_kernel()
        process.close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
@pytest.mark.parametrize("install_loop_handler", [False, True])
async def test_sigterm_on_worker_wakes_idle_kernel(
    edit_kernel: tuple[QueueManagerImpl, BaseProcess],
    install_loop_handler: bool,
) -> None:
    queues, process = edit_kernel
    code = dedent("""
        import asyncio
        import signal
        import threading

        loop = asyncio.get_running_loop()
    """)
    if install_loop_handler:
        code += dedent("""
            loop.add_signal_handler(signal.SIGUSR1, lambda: None)
            loop.remove_signal_handler(signal.SIGUSR1)
        """)
    # Deliver SIGTERM without interrupting the main thread's selector.
    code += dedent("""
        timer = threading.Timer(0.2, signal.raise_signal, [signal.SIGTERM])
        timer.daemon = True
        timer.start()
    """)
    queues.put_control_request(ExecuteScratchpadCommand(code=code))
    await asyncio.to_thread(process.join, timeout=5)
    assert process.exitcode == 0


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")
async def test_loop_signal_handler_survives_graceful_kernel_stop(
    edit_kernel: tuple[QueueManagerImpl, BaseProcess], tmp_path: Path
) -> None:
    queues, process = edit_kernel
    ready = tmp_path / "cleanup-started"
    delivered = tmp_path / "signal-delivered"
    code = dedent(f"""
        import asyncio
        import signal
        from pathlib import Path

        received = asyncio.Event()
        started = asyncio.Event()
        asyncio.get_running_loop().add_signal_handler(signal.SIGUSR1, received.set)

        async def background_task():
            started.set()
            try:
                await asyncio.Future()
            finally:
                Path({str(ready)!r}).touch()
                await asyncio.wait_for(received.wait(), timeout=3)
                Path({str(delivered)!r}).touch()

        task = asyncio.create_task(background_task())
        await started.wait()
    """)
    queues.put_control_request(ExecuteScratchpadCommand(code=code))
    queues.put_control_request(StopKernelCommand())
    # The kernel subprocess writes the marker from its cancellation handler.
    async with asyncio.timeout(5):
        while not ready.exists():  # noqa: ASYNC110, ASYNC240
            await asyncio.sleep(0.01)
    assert process.pid is not None
    os.kill(process.pid, signal.SIGUSR1)
    await asyncio.to_thread(process.join, timeout=5)
    assert process.exitcode == 0
    assert delivered.exists()  # noqa: ASYNC240


def test_close_kernel_default_does_not_block_on_join(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-graceful close must not join the kernel; the live server closes
    sessions on the event loop and joining there stalls it."""
    monkeypatch.setattr(
        "marimo._session.managers.kernel.try_kill_process_and_group",
        lambda _task: None,
    )

    queue_manager = Mock()
    queue_manager.win32_interrupt_queue = None
    manager = _make_manager(queue_manager)

    fake_task = Mock(spec=multiprocessing.Process)
    fake_task.is_alive.return_value = True
    manager.kernel_task = fake_task

    manager.close_kernel()

    fake_task.join.assert_not_called()
    queue_manager.put_control_request.assert_not_called()


def test_close_kernel_graceful_stops_and_joins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A graceful close requests a clean stop and joins so the kernel can
    flush pending work before it's killed."""
    monkeypatch.setattr(
        "marimo._session.managers.kernel.try_kill_process_and_group",
        lambda _task: None,
    )

    queue_manager = Mock()
    queue_manager.win32_interrupt_queue = None
    manager = _make_manager(queue_manager)

    fake_task = Mock(spec=multiprocessing.Process)
    fake_task.is_alive.return_value = True
    manager.kernel_task = fake_task

    manager.close_kernel(graceful=True)

    queue_manager.put_control_request.assert_called_once()
    # Lock in the bounded wait so an unbounded join() can't sneak back in.
    fake_task.join.assert_called_once_with(timeout=5)


def test_close_kernel_with_profile_path_reports_profile(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        "marimo._session.managers.kernel.try_kill_process_and_group",
        lambda _task: None,
    )

    queue_manager = Mock()
    queue_manager.win32_interrupt_queue = None
    manager = _make_manager(queue_manager)
    profile_path = tmp_path / "test.py.prof"
    # Stands in for the stats file the kernel writes as it exits.
    profile_path.touch()
    manager._profile_path = str(profile_path)

    fake_task = Mock(spec=multiprocessing.Process)
    fake_task.is_alive.return_value = True
    manager.kernel_task = fake_task

    manager.close_kernel()

    queue_manager.put_control_request.assert_called_once()
    queue_manager.close_queues.assert_called_once()
    assert (
        f"Writing profile statistics to {profile_path} ..."
        in capsys.readouterr().out
    )


@pytest.mark.parametrize(
    "kernel_exits", [False, True], ids=["timeout", "kernel-exits"]
)
def test_close_kernel_with_missing_profile_still_cleans_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, kernel_exits: bool
) -> None:
    kill_process = Mock()
    monkeypatch.setattr(
        "marimo._session.managers.kernel.try_kill_process_and_group",
        kill_process,
    )
    clock = Mock(spec=time)
    clock.monotonic.side_effect = [0.0, 0.0, 0.1 if kernel_exits else 60.0]
    clock.sleep.side_effect = [
        None,
        AssertionError("Profile wait did not stop"),
    ]
    monkeypatch.setattr("marimo._session.managers.kernel.time", clock)

    queue_manager = Mock()
    manager = _make_manager(queue_manager)
    manager._profile_path = str(tmp_path / "missing.prof")
    fake_task = Mock(spec=multiprocessing.Process)
    fake_task.is_alive.side_effect = [True, True, True, not kernel_exits]
    manager.kernel_task = fake_task

    manager.close_kernel()

    clock.sleep.assert_called_once_with(0.1)
    queue_manager.close_queues.assert_called_once()
    kill_process.assert_called_once_with(fake_task)
