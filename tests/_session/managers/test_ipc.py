# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import msgspec
import pytest

from marimo._messaging.input import InputReply
from marimo._session._venv import MarimoInstallation
from marimo._session.managers.ipc import construct_kernel_env


@pytest.mark.requires("zmq")
class TestIPCConnection:
    def test_input_channel_direction(self) -> None:
        """Test that input flows from host to kernel (not vice versa).

        Regression test for #7972 where the input channel Push/Pull
        directions were inverted, causing input() to fail in sandbox mode.
        """
        from marimo._ipc.connection import Connection

        host_conn, connection_info = Connection.create()
        kernel_conn = Connection.connect(connection_info)

        # Allow ZeroMQ connections to establish
        time.sleep(0.05)

        try:
            # Host sends input to kernel (what happens when user
            # responds to an input() prompt)
            test_input = InputReply("prompt", "user response")
            host_conn.input.queue.put(test_input)

            # Kernel receives input
            received = kernel_conn.input.queue.get(timeout=1.0)
            assert received == test_input
            assert kernel_conn.input.decoder is not None
            with pytest.raises(msgspec.ValidationError):
                kernel_conn.input.decoder.decode(
                    msgspec.msgpack.encode("unaddressed")
                )
        finally:
            host_conn.close()
            kernel_conn.close()


@pytest.mark.requires("zmq")
class TestIPCKernelManagerImpl:
    def test_venv_python_initial_value(self) -> None:
        """Test that venv_python is None before kernel starts."""
        from unittest.mock import MagicMock

        from marimo._session.managers.ipc import (
            IPCKernelManagerImpl,
            IPCQueueManagerImpl,
        )
        from marimo._session.model import SessionMode

        # Create minimal mocks for construction
        mock_ipc = MagicMock()
        queue_manager = IPCQueueManagerImpl(mock_ipc)
        connection_info = MagicMock()
        configs: dict = {}
        app_metadata = MagicMock()
        config_manager = MagicMock()

        # Create IPCKernelManagerImpl without starting kernel
        kernel_manager = IPCKernelManagerImpl(
            sandbox=True,
            queue_manager=queue_manager,
            connection_info=connection_info,
            mode=SessionMode.EDIT,
            configs=configs,
            app_metadata=app_metadata,
            config_manager=config_manager,
        )

        # venv_python should be None before kernel starts
        assert kernel_manager.venv_python is None
        assert kernel_manager.supports_scratchpad_cancellation is False


class TestSubprocessWrapper:
    def test_exitcode_uses_popen_returncode(self) -> None:
        from marimo._session.managers.ipc import _SubprocessWrapper

        process = MagicMock()
        process.poll.return_value = -9
        wrapper = _SubprocessWrapper(process)

        assert wrapper.exitcode == -9


@pytest.mark.requires("zmq")
class TestIPCQueueManagerImpl:
    def test_from_ipc_factory(self) -> None:
        """Test that IPCQueueManagerImpl.from_ipc() creates a valid instance."""
        from marimo._ipc import QueueManager as IPCQueueManager
        from marimo._session.managers.ipc import IPCQueueManagerImpl

        # Create the underlying IPC queue manager
        ipc_queue_manager, connection_info = IPCQueueManager.create()

        # Create wrapper using factory method
        wrapper = IPCQueueManagerImpl.from_ipc(ipc_queue_manager)

        # Verify wrapper has access to queues
        assert wrapper.control_queue is not None
        assert wrapper.completion_queue is not None
        assert wrapper.input_queue is not None
        assert wrapper.stream_queue is not None
        assert wrapper.set_ui_element_queue is not None

        # connection_info should be valid
        assert connection_info is not None

        # Clean up
        wrapper.close_queues()


class TestConstructKernelEnv:
    """Tests for construct_kernel_env, the pure-function that builds the
    environment dict for a kernel subprocess.

    Three scenarios are covered matching the real call-sites in
    IPCKernelManagerImpl.start_kernel():
      1. Ephemeral sandbox  (is_ephemeral_sandbox=True, writable=True)
      2. Configured writable venv  (is_ephemeral_sandbox=False, writable=True)
      3. Configured read-only venv with PYTHONPATH injection
    """

    BASE_ENV: dict[str, str] = {"PATH": "/usr/bin"}
    SANDBOX_PYTHON = "/tmp/sandbox/.venv/bin/python"
    CONFIGURED_PYTHON = "/home/user/.venvs/nb/bin/python"

    # -- ephemeral sandbox -------------------------------------------------

    def test_ephemeral_sandbox(self) -> None:
        env = construct_kernel_env(
            base_env={**self.BASE_ENV, "UV_PROJECT_ENVIRONMENT": "/old"},
            venv_python=self.SANDBOX_PYTHON,
            is_ephemeral_sandbox=True,
            writable=True,
        )
        # VIRTUAL_ENV points to the venv root (two parents above python)
        assert (
            Path(env["VIRTUAL_ENV"]) == Path(self.SANDBOX_PYTHON).parent.parent
        )
        # UV_PROJECT_ENVIRONMENT must be removed so the kernel doesn't
        # inherit the outer uv project.
        assert "UV_PROJECT_ENVIRONMENT" not in env
        # Ephemeral sandboxes are always writable.
        assert env["MARIMO_MANAGE_SCRIPT_METADATA"] == "true"

    def test_inherited_sandbox_identity_is_stripped(self) -> None:
        """A configured-venv kernel inside a sandboxed server must not
        inherit script routing from the server's environment."""
        env = construct_kernel_env(
            base_env={
                **self.BASE_ENV,
                "MARIMO_SANDBOX_MODE": "multi",
                "MARIMO_MANAGE_SCRIPT_METADATA": "true",
            },
            venv_python=self.CONFIGURED_PYTHON,
            is_ephemeral_sandbox=False,
            writable=False,
        )
        assert "MARIMO_SANDBOX_MODE" not in env
        assert "MARIMO_MANAGE_SCRIPT_METADATA" not in env

    # -- configured venvs --------------------------------------------------

    def test_configured_readonly_venv_with_pythonpath(self) -> None:
        env = construct_kernel_env(
            base_env=self.BASE_ENV,
            venv_python=self.CONFIGURED_PYTHON,
            is_ephemeral_sandbox=False,
            writable=False,
            kernel_pythonpath="/usr/lib/python3.11/site-packages",
        )
        assert env["PYTHONPATH"] == "/usr/lib/python3.11/site-packages"
        # Should NOT touch sandbox-only vars.
        assert "VIRTUAL_ENV" not in env
        assert "MARIMO_MANAGE_SCRIPT_METADATA" not in env

    def test_pythonpath_merges_with_existing(self) -> None:
        env = construct_kernel_env(
            base_env={**self.BASE_ENV, "PYTHONPATH": "/existing"},
            venv_python=self.CONFIGURED_PYTHON,
            is_ephemeral_sandbox=False,
            writable=False,
            kernel_pythonpath="/new",
        )
        assert env["PYTHONPATH"] == f"/new{os.pathsep}/existing"

    def test_writable_sets_manage_script_metadata(self) -> None:
        env = construct_kernel_env(
            base_env=self.BASE_ENV,
            venv_python=self.CONFIGURED_PYTHON,
            is_ephemeral_sandbox=False,
            writable=True,
        )
        assert env["MARIMO_MANAGE_SCRIPT_METADATA"] == "true"

    # -- safety ------------------------------------------------------------

    def test_does_not_mutate_base_env(self) -> None:
        base = {**self.BASE_ENV, "UV_PROJECT_ENVIRONMENT": "/old"}
        construct_kernel_env(
            base_env=base,
            venv_python=self.SANDBOX_PYTHON,
            is_ephemeral_sandbox=True,
            writable=True,
        )
        assert "UV_PROJECT_ENVIRONMENT" in base
        assert "VIRTUAL_ENV" not in base


class TestVirtualFileStorage:
    @staticmethod
    def _kernel_args(**overrides: object) -> object:
        from marimo._ast.app_config import _AppConfig
        from marimo._config.config import DEFAULT_CONFIG
        from marimo._ipc.types import ConnectionInfo, KernelArgs
        from marimo._runtime.commands import AppMetadata

        kwargs: dict = {
            "configs": {},
            "app_metadata": AppMetadata(
                query_params={}, cli_args={}, app_config=_AppConfig()
            ),
            "user_config": DEFAULT_CONFIG,
            "log_level": 0,
            "profile_path": None,
            "connection_info": ConnectionInfo(
                control=1,
                ui_element=2,
                completion=3,
                win32_interrupt=None,
                input=4,
                stream=5,
            ),
        }
        kwargs.update(overrides)
        return KernelArgs(**kwargs)

    def test_kernel_args_roundtrip(self) -> None:
        from marimo._ipc.types import KernelArgs

        args = self._kernel_args(virtual_file_storage="shared_memory")
        decoded = KernelArgs.decode_json(args.encode_json())
        assert decoded.virtual_file_storage == "shared_memory"

    def test_payload_without_field_decodes_to_none(self) -> None:
        """A payload from an older launcher lacks the field entirely."""
        import json

        from marimo._ipc.types import KernelArgs

        payload = json.loads(self._kernel_args().encode_json())
        payload.pop("virtual_file_storage")
        decoded = KernelArgs.decode_json(json.dumps(payload).encode())
        assert decoded.virtual_file_storage is None

    def test_manager_requests_shared_memory_when_available(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from marimo._session.managers.ipc import _virtual_file_storage
        from marimo._utils import platform

        monkeypatch.setattr(
            platform, "check_shared_memory_available", lambda: (True, "")
        )
        assert _virtual_file_storage() == "shared_memory"

    def test_manager_falls_back_to_none_without_shm(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from marimo._session.managers.ipc import _virtual_file_storage
        from marimo._utils import platform

        monkeypatch.setattr(
            platform,
            "check_shared_memory_available",
            lambda: (False, "/dev/shm unavailable"),
        )
        assert _virtual_file_storage() is None


def _make_manager(filename: str | None = None) -> object:
    from unittest.mock import MagicMock

    from marimo._session.managers.ipc import (
        IPCKernelManagerImpl,
        IPCQueueManagerImpl,
    )
    from marimo._session.model import SessionMode

    app_metadata = MagicMock()
    app_metadata.filename = filename
    return IPCKernelManagerImpl(
        sandbox=True,
        queue_manager=IPCQueueManagerImpl(MagicMock()),
        connection_info=MagicMock(),
        mode=SessionMode.EDIT,
        configs={},
        app_metadata=app_metadata,
        config_manager=MagicMock(),
    )


class TestProfilePath:
    def test_none_without_profile_dir(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from marimo._config.settings import GLOBAL_SETTINGS

        monkeypatch.setattr(GLOBAL_SETTINGS, "PROFILE_DIR", None)
        assert _make_manager("nb.py").profile_path is None

    def test_derived_from_profile_dir_and_filename(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from marimo._config.settings import GLOBAL_SETTINGS

        monkeypatch.setattr(GLOBAL_SETTINGS, "PROFILE_DIR", str(tmp_path))
        path = _make_manager("/some/dir/nb.py").profile_path
        assert path is not None
        assert path.startswith(str(tmp_path))
        assert "nb.py" in os.path.basename(path)


class TestCloseKernel:
    @pytest.fixture(autouse=True)
    def _disable_profiling(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from marimo._config.settings import GLOBAL_SETTINGS

        monkeypatch.setattr(GLOBAL_SETTINGS, "PROFILE_DIR", None)

    def _closable_manager(self) -> object:
        from unittest.mock import MagicMock

        manager = _make_manager("nb.py")
        manager.queue_manager = MagicMock()
        process = MagicMock()
        process.poll.return_value = None
        manager._process = process
        manager.kernel_task = None
        return manager

    def test_graceful_waits_bounded_for_exit(self) -> None:
        from marimo._session.managers.ipc import GRACEFUL_EXIT_TIMEOUT

        manager = self._closable_manager()
        manager.close_kernel(graceful=True)

        manager.queue_manager.request_kernel_stop.assert_called_once_with()
        manager.queue_manager.close_queues.assert_called_once()
        manager._process.wait.assert_called_once_with(
            timeout=GRACEFUL_EXIT_TIMEOUT
        )

    def test_default_close_does_not_wait(self) -> None:
        manager = self._closable_manager()
        manager.close_kernel()
        manager._process.wait.assert_not_called()

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
    @pytest.mark.parametrize("kernel_pgid", [100, 200])
    def test_close_before_kernel_creates_process_group(
        self, monkeypatch: pytest.MonkeyPatch, kernel_pgid: int
    ) -> None:
        from marimo._session.managers import ipc

        manager = self._closable_manager()
        manager._kernel_pid = 123
        manager.kernel_task = MagicMock()
        killpg = MagicMock()
        cleanup = MagicMock()
        monkeypatch.setattr(os, "getpgrp", lambda: 100)
        monkeypatch.setattr(os, "getpgid", lambda _pid: kernel_pgid)
        monkeypatch.setattr(os, "killpg", killpg)
        monkeypatch.setattr(ipc, "try_kill_process_and_group", cleanup)

        manager.close_kernel()

        if kernel_pgid == 100:
            killpg.assert_not_called()
        else:
            killpg.assert_called_once_with(kernel_pgid, ipc.signal.SIGTERM)
        cleanup.assert_called_once_with(manager.kernel_task)

    @pytest.mark.requires("zmq")
    @pytest.mark.parametrize("returncode", [None, 0])
    def test_close_without_kernel_receiver(
        self, returncode: int | None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import zmq

        from marimo._ipc.queue_manager import QueueManager
        from marimo._session.managers.ipc import IPCQueueManagerImpl

        original_send = zmq.Socket.send
        sent = False

        def send(
            socket: zmq.Socket[bytes], data: bytes, *, flags: int = 0
        ) -> None:
            nonlocal sent
            # Check before sending so a blocking regression fails, not hangs.
            assert flags == zmq.DONTWAIT
            sent = True
            original_send(socket, data, flags=flags)

        monkeypatch.setattr(zmq.Socket, "send", send)
        ipc, _ = QueueManager.create()
        manager = self._closable_manager()
        manager.queue_manager = IPCQueueManagerImpl(ipc)
        manager._process.poll.return_value = returncode
        try:
            manager.close_kernel()
            assert ipc.conn.context.closed
            assert sent == (returncode is None)
        finally:
            ipc.close_queues()

    @pytest.mark.requires("zmq")
    def test_stop_reaches_connected_kernel(self) -> None:
        import zmq

        from marimo._ipc.queue_manager import QueueManager
        from marimo._runtime.commands import StopKernelCommand
        from marimo._session.managers.ipc import IPCQueueManagerImpl

        host, info = QueueManager.create()
        kernel = QueueManager.connect(info)
        try:
            assert host.conn.control.socket.poll(1000, zmq.POLLOUT)
            IPCQueueManagerImpl(host).request_kernel_stop()
            assert kernel.control_queue.get(timeout=1) == StopKernelCommand()
        finally:
            kernel.close_queues()
            host.close_queues()

    def test_profiling_close_waits_for_flush(self) -> None:
        from marimo._session.managers.ipc import PROFILE_FLUSH_TIMEOUT

        manager = self._closable_manager()
        manager._profile_path = "/tmp/profile.stats"
        manager.close_kernel()
        manager._process.wait.assert_called_once_with(
            timeout=PROFILE_FLUSH_TIMEOUT
        )


class TestParseKernelInfo:
    def test_full_line(self) -> None:
        from marimo._session.managers.ipc import _parse_kernel_info

        pid, exe = _parse_kernel_info("KERNEL_INFO 1234 /env/bin/python")
        assert pid == 1234
        assert exe == "/env/bin/python"

    def test_tolerates_absence_and_junk(self) -> None:
        from marimo._session.managers.ipc import _parse_kernel_info

        assert _parse_kernel_info("") == (None, None)
        assert _parse_kernel_info("something else") == (None, None)
        assert _parse_kernel_info("KERNEL_INFO not-a-pid") == (None, None)

    def test_pid_only(self) -> None:
        from marimo._session.managers.ipc import _parse_kernel_info

        assert _parse_kernel_info("KERNEL_INFO 99") == (99, None)


@pytest.mark.parametrize(
    ("report_capabilities", "ready"),
    [(False, "KERNEL_READY"), (True, "KERNEL_READY scratchpad-cancellation")],
)
def test_launch_kernel_handshake_reports_identity(
    report_capabilities: bool, ready: str
) -> None:
    """The kernel prints KERNEL_READY then KERNEL_INFO <pid> <exe>, so a
    manager separated from the kernel by a launcher can target it."""
    import subprocess
    import sys as _sys

    code = (
        "from unittest.mock import patch, MagicMock\n"
        "import marimo._ipc.launch_kernel as lk\n"
        "with patch.object(\n"
        "    lk.KernelArgs, 'decode_json', return_value=MagicMock(user_config={}, "
        f"report_capabilities={report_capabilities})\n"
        "), patch.object(lk.QueueManager, 'connect', MagicMock()), \\\n"
        "        patch.object(lk.runtime, 'launch_kernel', MagicMock()):\n"
        "    lk.main()\n"
    )
    completed = subprocess.run(
        [_sys.executable, "-c", code],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    assert completed.returncode == 0, completed.stderr
    lines = completed.stdout.splitlines()
    assert lines[0] == ready
    from marimo._session.managers.ipc import _parse_kernel_info

    pid, exe = _parse_kernel_info(lines[1])
    assert pid is not None
    assert exe is not None


@pytest.mark.requires("zmq")
@pytest.mark.parametrize(
    ("outcome", "configured"),
    [
        ("exit", False),
        ("timeout", False),
        ("cancel", False),
        ("cancel", True),
        ("output", False),
        ("output", True),
        ("legacy", False),
        ("legacy", True),
        ("untagged", True),
        ("failed-upgrade", True),
    ],
)
async def test_startup_owns_kernel_process_and_pipes(
    outcome: str,
    configured: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from marimo._ast.app_config import _AppConfig
    from marimo._config.manager import get_default_config_manager
    from marimo._environments.environment import ProcessPlan
    from marimo._ipc import QueueManager
    from marimo._messaging.notification import (
        NotificationMessage,
        StartupProgressNotification,
    )
    from marimo._runtime.commands import AppMetadata
    from marimo._session.managers.ipc import (
        IPCKernelManagerImpl,
        IPCQueueManagerImpl,
        KernelStartupError,
    )
    from marimo._session.model import SessionMode
    from marimo._session.startup import SessionStartup

    started = asyncio.Event()
    output_received = asyncio.Event()
    event_loop = asyncio.get_running_loop()
    progress = SessionStartup()

    def notify(notification: NotificationMessage) -> None:
        assert asyncio.get_running_loop() is event_loop
        progress.notify(notification)
        if (
            isinstance(notification, StartupProgressNotification)
            and notification.logs
        ):
            output_received.set()

    async def ready(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        await reader.read(1)
        started.set()
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(ready, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    code = (
        "import socket, sys, time, signal; sys.stdin.read(); "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"socket.create_connection(('127.0.0.1', {port})).send(b'x'); "
        + ("" if configured else "print('KERNEL_READY', flush=True); ")
        + (
            # The launcher exits, but a descendant still holds its pipes.
            "import subprocess; "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
            "sys.exit(3)"
            if outcome == "exit"
            else "time.sleep(60)"
        )
    )
    output_ready = tmp_path / "output-ready"
    handshake_ready = tmp_path / "handshake-ready"
    successful_startup = outcome in (
        "output",
        "legacy",
        "untagged",
        "failed-upgrade",
    )
    if successful_startup:
        child_code = "import sys; sys.stdout.write('x' * 131072)"
        ready = "KERNEL_READY"
        if outcome == "output":
            ready += " scratchpad-cancellation"
        handshake = f"print({ready!r}, flush=True)\n"
        if not configured:
            handshake += "print(f'KERNEL_INFO {os.getpid()} {sys.executable}', flush=True)\n"
        code = (
            "import json, socket, sys, os, subprocess, time\n"
            "from pathlib import Path\n"
            "assert json.load(sys.stdin)['report_capabilities']\n"
            f"socket.create_connection(('127.0.0.1', {port})).send(b'x')\n"
            "print('Resolving runtime', file=sys.stderr, flush=True)\n"
            f"while not Path({str(handshake_ready)!r}).exists(): time.sleep(0.01)\n"
            f"{handshake}"
            f"while not Path({str(output_ready)!r}).exists(): time.sleep(0.01)\n"
            "print('Runtime output', file=sys.stderr, flush=True)\n"
            # Inherit the kernel's stdout and fill more than the pipe buffer.
            f"result = subprocess.run([sys.executable, '-c', {child_code!r}], stdout=sys.stdout)\n"
            "sys.exit(result.returncode)\n"
        )
    sandbox = MagicMock()
    sandbox.launch_async = AsyncMock(
        return_value=ProcessPlan(
            argv=(sys.executable, "-c", code),
            env=os.environ.copy(),
            start_new_session=True,
        )
    )
    monkeypatch.setattr(
        "marimo._environments.sandbox.NotebookSandbox", lambda *_: sandbox
    )
    tagged = outcome not in ("untagged", "failed-upgrade")
    if configured:
        monkeypatch.setattr(
            "marimo._session.managers.ipc.get_configured_venv_python",
            lambda *_args, **_kwargs: sys.executable,
        )
        monkeypatch.setattr(
            "marimo._session.managers.ipc.get_marimo_installation",
            AsyncMock(
                return_value=MarimoInstallation(
                    "0.25.2" if tagged else "0.25.1", tagged
                )
            ),
        )
        popen = subprocess.Popen
        # Windows cleanup also uses Popen for taskkill; only replace the kernel.
        monkeypatch.setattr(
            "marimo._session.managers.ipc.subprocess.Popen",
            lambda cmd, **kwargs: popen(
                [sys.executable, "-c", code]
                if cmd
                == [sys.executable, "-P", "-m", "marimo._ipc.launch_kernel"]
                else cmd,
                **kwargs,
            ),
        )
    monkeypatch.setenv(
        "MARIMO_KERNEL_STARTUP_TIMEOUT", "1" if outcome == "timeout" else "30"
    )
    queues, connection_info = QueueManager.create()
    manager = IPCKernelManagerImpl(
        sandbox=not configured,
        queue_manager=IPCQueueManagerImpl.from_ipc(queues),
        connection_info=connection_info,
        mode=SessionMode.EDIT,
        configs={},
        app_metadata=AppMetadata(
            query_params={},
            filename=None,
            cli_args={},
            argv=None,
            app_config=_AppConfig(),
        ),
        config_manager=get_default_config_manager(current_path=None),
        on_notification=notify,
    )
    if outcome == "failed-upgrade":
        from marimo._environments.uv import UvCommandError

        config = manager.config_manager.get_config(hide_secrets=False)
        config.venv.writable = True
        monkeypatch.setattr(
            manager.config_manager, "get_config", lambda **_: config
        )
        monkeypatch.setattr(
            "marimo._session._venv.uv_async",
            AsyncMock(side_effect=UvCommandError(["uv"], 1, "", "offline")),
        )
    startup = asyncio.create_task(manager.start_kernel())
    try:
        await asyncio.wait_for(started.wait(), 5)
        if successful_startup:
            await asyncio.wait_for(output_received.wait(), 5)
            assert not startup.done()
            expected_progress = StartupProgressNotification(
                phase="starting-kernel",
                logs="Resolving runtime\n",
                log_mode="replace",
            )
            assert progress.view.startup_progress == expected_progress
            handshake_ready.touch()  # noqa: ASYNC240
            await asyncio.wait_for(startup, 5)
            assert manager.supports_scratchpad_results is tagged
            assert manager.supports_scratchpad_cancellation is (
                outcome == "output"
            )
            output_ready.touch()  # noqa: ASYNC240
            assert manager.kernel_task is not None
            await asyncio.to_thread(manager.kernel_task.join, 5)
            assert manager.kernel_task.exitcode == 0
            assert progress.view.startup_progress == expected_progress
        elif outcome == "cancel":
            startup.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(startup, 5)
        else:
            message = (
                "exit code 3" if outcome == "exit" else "did not become ready"
            )
            with pytest.raises(KernelStartupError, match=message):
                await asyncio.wait_for(startup, 5)
        assert not manager.is_alive()
        if not successful_startup:
            assert manager.notebook_sandbox is None
    finally:
        startup.cancel()
        await asyncio.gather(startup, return_exceptions=True)
        await manager._cleanup_failed_start()
        manager.queue_manager.close_queues()
        server.close()
        await server.wait_closed()
