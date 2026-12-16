from __future__ import annotations

import asyncio
import signal
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from unittest import mock

import pytest

from marimo._config.config import merge_default_config
from marimo._config.config_schema import (
    MarimoConfig,
)
from marimo._config.manager import (
    MarimoConfigManager,
    UserConfigStore,
)
from marimo._loggers import get_log_directory
from marimo._messaging.notification import AlertNotification
from marimo._server.lsp import (
    _PORT_ALLOCATION_COOLDOWN_SECONDS,
    BasedpyrightServer,
    BaseLspServer,
    CompositeLspServer,
    CopilotLspServer,
    PyLspServer,
    PyreflyServer,
    TyServer,
    any_lsp_server_running,
)
from marimo._server.models.lsp import LspServerId
from marimo._utils.platform import is_windows

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def mock_process():
    process = mock.MagicMock()
    process.returncode = None
    return process


@pytest.fixture
def mock_popen(mock_process: mock.MagicMock) -> Iterator[mock.MagicMock]:
    with mock.patch("subprocess.Popen", return_value=mock_process) as popen:
        yield popen


@pytest.fixture
def mock_which():
    with mock.patch("shutil.which", return_value="/mock/path") as which:
        yield which


class MockLspServer(BaseLspServer):
    id = "mock"

    def validate_requirements(self) -> str | Literal[True]:
        return True

    def get_command(self) -> list[str]:
        return ["mock_binary", "--port", str(self.port)]

    def missing_binary_alert(self) -> AlertNotification:
        return AlertNotification(
            title="Mock Alert", description="Mock missing binary"
        )


async def test_base_lsp_server_start_stop(
    mock_popen: mock.MagicMock,
    mock_process: mock.MagicMock,
):
    server = MockLspServer(port=8000)
    server.validate_requirements = mock.MagicMock(return_value=False)

    # Without binary install
    alert = await server.start()
    assert alert is not None
    assert alert.title == "Mock Alert"
    assert alert.description == "Mock missing binary"

    server.validate_requirements = mock.MagicMock(return_value=True)

    # Skip readiness polling: the mock process doesn't listen on a TCP
    # port, so _wait_until_ready would poll for its full 5 s timeout.
    with mock.patch.object(server, "_wait_until_ready", return_value=True):
        alert = await server.start()
    assert alert is None
    mock_popen.assert_called_once()
    assert (
        mock_popen.call_args.kwargs["env"]["MARIMO_LSP_TOKEN"]
        == server.auth_token
    )
    assert (
        server.is_running() is True
    )  # Process exists and is running (returncode is None)

    # Test stop - on Unix, should kill the process group
    if is_windows():
        server.stop()
        mock_process.terminate.assert_called_once()
    else:
        mock_process.pid = 12345
        with (
            mock.patch("os.getpgid", return_value=12345) as mock_getpgid,
            mock.patch("os.killpg") as mock_killpg,
        ):
            server.stop()
            mock_getpgid.assert_called_once_with(12345)
            mock_killpg.assert_called_once_with(12345, signal.SIGTERM)
    # Verify wait was called with timeout for graceful shutdown
    mock_process.wait.assert_called_once_with(timeout=2)
    assert server.process is None


@pytest.mark.parametrize(
    "server_type",
    [
        PyLspServer,
        CopilotLspServer,
        BasedpyrightServer,
        TyServer,
        PyreflyServer,
    ],
)
async def test_lsp_launch_keeps_token_out_of_argv(
    server_type: type[BaseLspServer],
    tmp_path: Path,
    mock_popen: mock.MagicMock,
):
    server = server_type(port=8000)
    lsp_dir = tmp_path / "_lsp"
    lsp_dir.mkdir()
    (lsp_dir / "index.cjs").touch()
    ty_module = mock.MagicMock()
    ty_module.find_ty_bin.return_value = "/path/to/ty"
    pyrefly_module = mock.MagicMock()
    pyrefly_module.get_pyrefly_bin.return_value = "/path/to/pyrefly"

    # Stub installed dependencies, but exercise each real get_command()
    # and the actual argv passed to Popen.
    with (
        mock.patch("marimo._server.lsp.DependencyManager"),
        mock.patch(
            "marimo._server.lsp.marimo_package_path", return_value=tmp_path
        ),
        mock.patch.dict(
            "sys.modules",
            {"ty.__main__": ty_module, "pyrefly.__main__": pyrefly_module},
        ),
        mock.patch.object(server, "validate_requirements", return_value=True),
        mock.patch.object(server, "_wait_until_ready", return_value=True),
        mock.patch.object(server, "_signal_process_tree"),
    ):
        try:
            assert await server.start() is None
            mock_popen.assert_called_once()
            command = mock_popen.call_args.args[0]
            assert command
            assert all(server.auth_token not in arg for arg in command)
            assert (
                mock_popen.call_args.kwargs["env"]["MARIMO_LSP_TOKEN"]
                == server.auth_token
            )
        finally:
            server.stop()


async def test_base_lsp_server_stop_force_kill_on_timeout(
    mock_popen: mock.MagicMock,
    mock_process: mock.MagicMock,
):
    """Test that stop() force kills the process if it doesn't respond to terminate."""
    del mock_popen
    import subprocess

    server = MockLspServer(port=8000)
    server.validate_requirements = mock.MagicMock(return_value=True)

    # Skip readiness polling: the mock process doesn't listen on a TCP
    # port, so _wait_until_ready would poll for its full 5 s timeout.
    with mock.patch.object(server, "_wait_until_ready", return_value=True):
        await server.start()

    # Make wait() raise TimeoutExpired to simulate hung process
    mock_process.wait.side_effect = [
        subprocess.TimeoutExpired("cmd", 2),  # First wait (terminate)
        None,  # Second wait (after kill)
    ]

    if is_windows():
        server.stop()
        mock_process.terminate.assert_called_once()
        mock_process.kill.assert_called_once()
    else:
        mock_process.pid = 12345
        with (
            mock.patch("os.getpgid", return_value=12345),
            mock.patch("os.killpg") as mock_killpg,
        ):
            server.stop()
            # Should have been called twice: SIGTERM then SIGKILL
            assert mock_killpg.call_count == 2
            mock_killpg.assert_any_call(12345, signal.SIGTERM)
            mock_killpg.assert_any_call(12345, signal.SIGKILL)

    # wait should be called twice: once after terminate, once after kill
    assert mock_process.wait.call_count == 2
    assert server.process is None


@pytest.mark.skipif(is_windows(), reason="Unix-only process group test")
async def test_base_lsp_server_stop_noop_on_process_lookup_error(
    mock_popen: mock.MagicMock,
    mock_process: mock.MagicMock,
):
    """Test that stop() treats ProcessLookupError as a no-op (already exited)."""
    del mock_popen

    server = MockLspServer(port=8000)
    server.validate_requirements = mock.MagicMock(return_value=True)

    with mock.patch.object(server, "_wait_until_ready", return_value=True):
        await server.start()

    mock_process.pid = 12345
    with mock.patch("os.getpgid", side_effect=ProcessLookupError):
        server.stop()
        # ProcessLookupError means process already exited; should not
        # fall back to terminate/kill.
        mock_process.terminate.assert_not_called()
    assert server.process is None


async def test_base_lsp_server_start_lock_prevents_concurrent_starts(
    mock_popen: mock.MagicMock,
    mock_process: mock.MagicMock,
):
    """Test that start() uses a lock to prevent race conditions."""
    del mock_process
    import asyncio

    server = MockLspServer(port=8000)
    server.validate_requirements = mock.MagicMock(return_value=True)

    # Skip readiness polling: the mock process doesn't listen on a TCP
    # port, so _wait_until_ready would poll for its full 5 s timeout.
    with mock.patch.object(server, "_wait_until_ready", return_value=True):
        results = await asyncio.gather(
            server.start(),
            server.start(),
            server.start(),
        )

    # All should succeed (return None), but Popen should only be called once
    assert all(r is None for r in results)
    # Only one Popen call due to the lock
    mock_popen.assert_called_once()


async def test_base_lsp_server_missing_binary(mock_which: mock.MagicMock):
    server = MockLspServer(port=8000)
    mock_which.return_value = None
    server.validate_requirements = mock.MagicMock(return_value=False)
    alert = await server.start()
    assert alert is not None
    assert alert.title == "Mock Alert"


async def test_pylsp_server():
    import sys

    server = PyLspServer(port=8000)

    assert isinstance(server.validate_requirements(), (str, bool))
    assert server.get_command() == [
        sys.executable,
        "-P",
        "-m",
        "marimo._server._pylsp",
        "--port",
        "8000",
        "--log-file",
        str(get_log_directory() / "pylsp.log"),
    ]
    alert = server.missing_binary_alert()
    assert "Python LSP" in alert.title


def test_copilot_server():
    server = CopilotLspServer(port=8000)
    assert isinstance(server.validate_requirements(), (str, bool))
    if server._lsp_bin().exists():
        assert "node" in server.get_command()
        assert str(8000) in server.get_command()
    else:
        assert server.get_command() == []
    alert = server.missing_binary_alert()
    assert "GitHub Copilot" in alert.title


def test_copilot_server_uses_typed_format(tmp_path: Path) -> None:
    """Test that copilot uses the new typed format instead of shell commands."""
    from unittest import mock

    server = CopilotLspServer(port=8000)

    # Create LSP directory with spaces
    lsp_dir_with_spaces = tmp_path / "my folder with spaces"
    lsp_dir_with_spaces.mkdir(parents=True)

    # Create the required files
    lsp_bin = lsp_dir_with_spaces / "index.cjs"
    lsp_bin.touch()

    copilot_dir = lsp_dir_with_spaces / "copilot"
    copilot_dir.mkdir()
    copilot_bin = copilot_dir / "language-server.cjs"
    copilot_bin.touch()

    # Mock the _lsp_dir method to return our test directory
    with mock.patch.object(
        server, "_lsp_dir", return_value=lsp_dir_with_spaces
    ):
        command = server.get_command()

        # Find the --lsp argument
        lsp_arg_index = command.index("--lsp")
        lsp_command = command[lsp_arg_index + 1]

        # The command should use the new typed format
        assert lsp_command.startswith("copilot:")
        assert str(copilot_bin) in lsp_command
        # Should NOT contain shell commands like "node" or "--stdio"
        assert "node" not in lsp_command
        assert "--stdio" not in lsp_command


def test_copilot_server_node_version_validation():
    server = CopilotLspServer(port=8000)

    # Test missing node
    with mock.patch(
        "marimo._dependencies.dependencies.DependencyManager.which",
        return_value=None,
    ):
        result = server.validate_requirements()
        assert isinstance(result, str)
        assert "node.js binary is missing" in result

    # Test node version < 20
    with (
        mock.patch(
            "marimo._dependencies.dependencies.DependencyManager.which",
            return_value="/usr/bin/node",
        ),
        mock.patch("subprocess.run") as mock_run,
    ):
        mock_run.return_value = mock.MagicMock(
            returncode=0, stdout="v18.17.0\n"
        )
        result = server.validate_requirements()
        assert isinstance(result, str)
        assert "Node.js version 18.17.0 is too old" in result
        assert "requires Node.js version 20 or higher" in result

    # Test node version >= 20
    with (
        mock.patch(
            "marimo._dependencies.dependencies.DependencyManager.which",
            return_value="/usr/bin/node",
        ),
        mock.patch("subprocess.run") as mock_run,
    ):
        mock_run.return_value = mock.MagicMock(
            returncode=0, stdout="v20.10.0\n"
        )
        result = server.validate_requirements()
        assert result is True

    # Test subprocess failure (fail open)
    with (
        mock.patch(
            "marimo._dependencies.dependencies.DependencyManager.which",
            return_value="/usr/bin/node",
        ),
        mock.patch("subprocess.run") as mock_run,
    ):
        mock_run.return_value = mock.MagicMock(
            returncode=1, stderr="Command failed"
        )
        result = server.validate_requirements()
        assert result is True  # Should fail open

    # Test exception during version check (fail open)
    with (
        mock.patch(
            "marimo._dependencies.dependencies.DependencyManager.which",
            return_value="/usr/bin/node",
        ),
        mock.patch("subprocess.run", side_effect=Exception("Network error")),
    ):
        result = server.validate_requirements()
        assert result is True  # Should fail open


def _config(*, copilot: bool) -> MarimoConfig:
    return merge_default_config(
        {
            "language_servers": {"pylsp": {"enabled": False}},
            "completion": {"copilot": "github" if copilot else False},
        }
    )


def _config_reader(*, copilot: bool) -> mock.Mock:
    config_reader = mock.Mock()
    config_reader.get_config.return_value = _config(copilot=copilot)
    return config_reader


@contextmanager
def _startable_without_process(server: BaseLspServer) -> Iterator[None]:
    """Let `server.start()` run through port allocation without launching.

    `start` treats an empty command as a disabled server and returns right
    after allocating the port.
    """
    with (
        mock.patch.object(server, "validate_requirements", return_value=True),
        mock.patch.object(server, "get_command", return_value=[]),
    ):
        yield


@pytest.mark.asyncio
async def test_composite_server_allocates_ports_on_start() -> None:
    config_reader = _config_reader(copilot=False)
    server = CompositeLspServer(config_reader, min_port=8000, editor_port=8000)
    copilot = server.servers["copilot"]
    server.servers["ty"].port = 8001

    with (
        mock.patch(
            "marimo._server.lsp.find_free_port", return_value=8002
        ) as find_free_port,
        _startable_without_process(copilot),
    ):
        assert not await server.start()
        find_free_port.assert_not_called()

        config_reader.get_config.return_value = _config(copilot=True)
        assert not await server.start()

    find_free_port.assert_called_once_with(
        8000, addr="127.0.0.1", exclude={8000, 8001}
    )
    assert copilot.port == 8002


@pytest.mark.asyncio
async def test_composite_server_recovers_from_port_allocation_failure() -> (
    None
):
    server = CompositeLspServer(_config_reader(copilot=True), min_port=8000)
    copilot = server.servers["copilot"]

    with (
        mock.patch(
            "marimo._server.lsp.find_free_port",
            side_effect=[RuntimeError("No free port"), 8001],
        ),
        _startable_without_process(copilot),
    ):
        alert = await server.start()
        assert alert is not None
        assert "Could not allocate a loopback port" in alert.description
        assert copilot.port is None

        assert (await server.restart()).success
        assert copilot.port == 8001


@pytest.mark.asyncio
async def test_repeated_port_allocation_failure_skips_launch() -> None:
    server = CompositeLspServer(_config_reader(copilot=True), min_port=8000)
    copilot = server.servers["copilot"]

    with (
        mock.patch(
            "marimo._server.lsp.find_free_port",
            side_effect=RuntimeError("No free port"),
        ),
        _startable_without_process(copilot),
    ):
        assert await server.start() is not None
        assert await server.start() is None
        copilot.get_command.assert_not_called()  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_port_allocation_cooldown() -> None:
    server = CompositeLspServer(_config_reader(copilot=True), min_port=8000)
    copilot = server.servers["copilot"]

    with (
        mock.patch(
            "marimo._server.lsp.find_free_port",
            side_effect=RuntimeError("No free port"),
        ) as find_free_port,
        mock.patch("marimo._server.lsp.time") as clock,
        _startable_without_process(copilot),
    ):
        clock.monotonic.return_value = 1000.0
        await copilot.start()
        await copilot.start()
        assert find_free_port.call_count == 1

        await copilot.restart_server()
        assert find_free_port.call_count == 2

        clock.monotonic.return_value += _PORT_ALLOCATION_COOLDOWN_SECONDS
        await copilot.start()
        assert find_free_port.call_count == 3


@pytest.mark.asyncio
async def test_restart_reports_failure_despite_concurrent_start() -> None:
    server = CompositeLspServer(_config_reader(copilot=True), min_port=8000)
    copilot = server.servers["copilot"]
    stopped = asyncio.Event()

    with (
        mock.patch(
            "marimo._server.lsp.find_free_port",
            side_effect=RuntimeError("No free port"),
        ),
        mock.patch.object(copilot, "stop", side_effect=stopped.set),
        _startable_without_process(copilot),
    ):

        async def start_during_restart() -> None:
            await stopped.wait()
            await server.start()

        response, _ = await asyncio.gather(
            server.restart([LspServerId("copilot")]), start_during_restart()
        )

    assert not response.success
    assert response.restarted == []
    assert "Could not allocate a loopback port" in response.errors["copilot"]


@pytest.mark.asyncio
async def test_restart_may_reuse_own_port() -> None:
    server = CompositeLspServer(_config_reader(copilot=True), min_port=8000)
    copilot = server.servers["copilot"]

    with (
        mock.patch(
            "marimo._server.lsp.find_free_port", return_value=8001
        ) as find_free_port,
        _startable_without_process(copilot),
    ):
        assert not await server.start()
        response = await server.restart([LspServerId("copilot")])
        assert response.restarted == ["copilot"]

    assert find_free_port.call_args_list == [
        mock.call(8000, addr="127.0.0.1", exclude=set()),
        mock.call(8000, addr="127.0.0.1", exclude=set()),
    ]
    assert copilot.port == 8001


def test_composite_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        UserConfigStore,
        "get_config_path",
        lambda _: str(tmp_path / ".marimo.toml"),
    )

    def as_reader(
        completion_config: dict[str, Any], config: dict[str, Any]
    ) -> MarimoConfigManager:
        return MarimoConfigManager(UserConfigStore()).with_overrides(
            {
                "completion": completion_config,
                "language_servers": config,
                "experimental": {"lsp": True},
            }
        )

    with mock.patch("marimo._server.lsp.DependencyManager") as mock_dm:
        mock_dm.pylsp = mock.MagicMock()
        mock_dm.pylsp.has.return_value = True
        total_lsp_servers = 5
        language_config = {
            "pylsp": {"enabled": True},
            "ty": {"enabled": True},
            "pyrefly": {"enabled": True},
            "basedpyright": {"enabled": True},
        }
        completion_config = {
            "copilot": True,
            "activate_on_typing": True,
            "signature_hint_on_typing": False,
        }
        config_reader = as_reader(completion_config, language_config)
        config = config_reader.get_config()
        server = CompositeLspServer(config_reader, min_port=8000)
        assert (
            len(server.servers) == total_lsp_servers
        )  # Both pylsp and copilot enabled
        assert server._is_enabled(config, "pylsp") is True
        assert server._is_enabled(config, "copilot") is True
        assert server._is_enabled(config, "ty") is True
        assert server._is_enabled(config, "pyrefly") is True
        assert server._is_enabled(config, "basedpyright") is True

        # Test with only pylsp
        language_config = {"pylsp": {"enabled": True}}
        completion_config = {
            "copilot": False,
            "activate_on_typing": True,
            "signature_hint_on_typing": False,
        }
        config_reader = as_reader(completion_config, language_config)
        config = config_reader.get_config()
        server = CompositeLspServer(config_reader, min_port=8000)
        assert len(server.servers) == total_lsp_servers
        assert server._is_enabled(config, "pylsp") is True
        assert server._is_enabled(config, "copilot") is False
        assert server._is_enabled(config, "ty") is False
        assert server._is_enabled(config, "pyrefly") is False

        # Test with only ty enabled
        language_config = {
            "ty": {"enabled": True},
            "pylsp": {"enabled": False},
            "basedpyright": {"enabled": False},
            "pyrefly": {"enabled": False},
        }
        completion_config = {
            "copilot": False,
            "activate_on_typing": True,
            "signature_hint_on_typing": False,
        }
        config_reader = as_reader(completion_config, language_config)
        config = config_reader.get_config()
        server = CompositeLspServer(config_reader, min_port=8000)
        assert len(server.servers) == total_lsp_servers
        assert server._is_enabled(config, "pylsp") is False
        assert server._is_enabled(config, "basedpyright") is False
        assert server._is_enabled(config, "copilot") is False
        assert server._is_enabled(config, "ty") is True
        assert server._is_enabled(config, "pyrefly") is False

        # Test with only basedpyright enabled
        language_config = {
            "basedpyright": {"enabled": True},
            "pylsp": {"enabled": False},
            "ty": {"enabled": False},
            "pyrefly": {"enabled": False},
        }
        completion_config = {
            "copilot": False,
            "activate_on_typing": True,
            "signature_hint_on_typing": False,
        }
        config_reader = as_reader(completion_config, language_config)
        config = config_reader.get_config()
        server = CompositeLspServer(config_reader, min_port=8000)
        assert len(server.servers) == total_lsp_servers
        assert server._is_enabled(config, "pylsp") is False
        assert server._is_enabled(config, "basedpyright") is True
        assert server._is_enabled(config, "copilot") is False
        assert server._is_enabled(config, "ty") is False
        assert server._is_enabled(config, "pyrefly") is False

        # Test with only pyrefly enabled
        language_config = {
            "pyrefly": {"enabled": True},
            "pylsp": {"enabled": False},
            "basedpyright": {"enabled": False},
            "ty": {"enabled": False},
        }
        completion_config = {
            "copilot": False,
            "activate_on_typing": True,
            "signature_hint_on_typing": False,
        }
        config_reader = as_reader(completion_config, language_config)
        config = config_reader.get_config()
        server = CompositeLspServer(config_reader, min_port=8000)
        assert len(server.servers) == total_lsp_servers
        assert server._is_enabled(config, "pylsp") is False
        assert server._is_enabled(config, "basedpyright") is False
        assert server._is_enabled(config, "copilot") is False
        assert server._is_enabled(config, "ty") is False
        assert server._is_enabled(config, "pyrefly") is True

        # Test with nothing enabled
        language_config = {"pylsp": {"enabled": False}}
        completion_config = {
            "copilot": False,
            "activate_on_typing": True,
            "signature_hint_on_typing": False,
        }
        config_reader = as_reader(completion_config, language_config)
        config = config_reader.get_config()
        server = CompositeLspServer(config_reader, min_port=8000)
        assert len(server.servers) == total_lsp_servers
        assert server._is_enabled(config, "pylsp") is False
        assert server._is_enabled(config, "copilot") is False
        assert server._is_enabled(config, "ty") is False


def test_basedpyright_server_uses_typed_format():
    """Test that basedpyright uses the new typed format."""
    server = BasedpyrightServer(port=8000)
    command = server.get_command()

    # Find the --lsp argument
    lsp_arg_index = command.index("--lsp")
    lsp_command = command[lsp_arg_index + 1]

    # Should use typed format
    assert lsp_command == "basedpyright:basedpyright-langserver"
    assert lsp_command.startswith("basedpyright:")
    # Should NOT contain shell arguments
    assert "--stdio" not in lsp_command


def test_pyrefly_server_uses_typed_format():
    """Test that pyrefly server uses the new typed format."""
    from unittest import mock

    # Mock the entire pyrefly module and its find_pyrefly_bin function
    mock_pyrefly_module = mock.MagicMock()
    mock_pyrefly_module.get_pyrefly_bin.return_value = (
        "/path/to/pyrefly/binary"
    )

    with mock.patch.dict(
        "sys.modules",
        {
            "pyrefly": mock_pyrefly_module,
            "pyrefly.__main__": mock_pyrefly_module,
        },
    ):
        server = PyreflyServer(port=8000)
        command = server.get_command()

        # Find the --lsp argument
        lsp_arg_index = command.index("--lsp")
        lsp_command = command[lsp_arg_index + 1]

        # Should use typed format
        assert lsp_command == "pyrefly:/path/to/pyrefly/binary"
        assert lsp_command.startswith("pyrefly:")
        # Should NOT contain shell arguments
        assert "server" not in lsp_command


def test_ty_server_uses_typed_format():
    """Test that ty server uses the new typed format."""
    from unittest import mock

    # Mock the entire ty module and its find_ty_bin function
    mock_ty_module = mock.MagicMock()
    mock_ty_module.find_ty_bin.return_value = "/path/to/ty/binary"

    with (
        mock.patch.dict(
            "sys.modules",
            {"ty": mock_ty_module, "ty.__main__": mock_ty_module},
        ),
        mock.patch("shutil.which", return_value="/global/bin/ty"),
    ):
        server = TyServer(port=8000)
        command = server.get_command()

        # Find the --lsp argument
        lsp_arg_index = command.index("--lsp")
        lsp_command = command[lsp_arg_index + 1]

        # Should use typed format
        assert lsp_command == "ty:/path/to/ty/binary"
        assert lsp_command.startswith("ty:")
        # Should NOT contain shell arguments
        assert "server" not in lsp_command


def test_ty_server_handles_spaces_in_path():
    """Test that ty server handles paths with spaces correctly."""
    from unittest import mock

    # Mock the entire ty module and its find_ty_bin function
    mock_ty_module = mock.MagicMock()
    mock_ty_module.find_ty_bin.return_value = "/path/with spaces/ty"

    with mock.patch.dict(
        "sys.modules", {"ty": mock_ty_module, "ty.__main__": mock_ty_module}
    ):
        server = TyServer(port=8000)
        command = server.get_command()

        # Find the --lsp argument
        lsp_arg_index = command.index("--lsp")
        lsp_command = command[lsp_arg_index + 1]

        # Should use typed format and preserve the path with spaces
        assert lsp_command == "ty:/path/with spaces/ty"
        assert "/path/with spaces/ty" in lsp_command


@pytest.mark.parametrize("installed", [False, True])
@pytest.mark.parametrize("on_path", [False, True])
@pytest.mark.parametrize("node_available", [False, True])
async def test_ty_server_availability(
    installed: bool, on_path: bool, node_available: bool
) -> None:
    server = TyServer(port=8000)
    with (
        mock.patch(
            "marimo._cli.install_hints.infer_package_manager",
            return_value="pip",
        ),
        mock.patch(
            "marimo._server.lsp.DependencyManager.ty.has",
            return_value=installed,
        ),
        mock.patch(
            "shutil.which",
            side_effect={
                "ty": "/global/bin/ty" if on_path else None,
                "node": "/bin/node" if node_available else None,
            }.get,
        ),
        mock.patch.object(
            BaseLspServer, "_start_internal", new_callable=mock.AsyncMock
        ) as start,
    ):
        validation = server.validate_requirements()
        if not (installed or on_path):
            assert (
                validation
                == "ty is missing. Install it with `python -m pip install ty`."
            )
        elif not node_available:
            assert (
                validation
                == "node.js binary is missing. Install node at https://nodejs.org/."
            )
        else:
            assert validation is True

        await server.start()
        assert start.await_count == int(installed or on_path)


async def test_ty_server_missing_node_alerts_once(
    mock_popen: mock.MagicMock,
) -> None:
    server = TyServer(port=8000)
    with (
        mock.patch(
            "marimo._server.lsp.DependencyManager.ty.has", return_value=True
        ),
        mock.patch("shutil.which", return_value=None) as which,
        mock.patch.object(server, "get_command", return_value=["node", "lsp"]),
        mock.patch.object(server, "_wait_until_ready", return_value=True),
        mock.patch.object(server, "_signal_process_tree"),
    ):
        try:
            alerts = await asyncio.gather(
                server.start(), server.start(), server.start()
            )
            assert alerts == [server.missing_binary_alert(), None, None]
            assert await server.start() is None
            mock_popen.assert_not_called()

            # An explicit restart must still report the unresolved error.
            assert (
                await server.restart_server() == server.missing_binary_alert()
            )
            assert await server.start() is None

            # Installing Node allows a subsequent automatic retry to succeed.
            which.return_value = "/bin/node"
            assert await server.start() is None
            mock_popen.assert_called_once()
            assert server.is_running()

            server.stop()
            which.return_value = None
            assert await server.start() == server.missing_binary_alert()
        finally:
            server.stop()


def test_ty_server_missing_binary() -> None:
    server = TyServer(port=8000)
    with (
        mock.patch.dict("sys.modules", {"ty": None, "ty.__main__": None}),
        mock.patch("shutil.which", return_value=None),
        pytest.raises(
            FileNotFoundError, match="ty executable not found on PATH"
        ),
    ):
        server.get_command()


async def test_ty_server_starts_with_binary_on_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mock_popen: mock.MagicMock,
):
    bin_dir = tmp_path / "global tools"
    bin_dir.mkdir()
    binary = bin_dir / ("ty.exe" if is_windows() else "ty")
    binary.touch(mode=0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    server = TyServer(port=8000)

    with (
        mock.patch.dict("sys.modules", {"ty": None, "ty.__main__": None}),
        mock.patch(
            "marimo._server.lsp.DependencyManager.which",
            return_value=True,
        ),
        mock.patch.object(server, "_wait_until_ready", return_value=True),
        mock.patch.object(server, "_signal_process_tree"),
    ):
        try:
            assert await server.start() is None
            mock_popen.assert_called_once()
            command = mock_popen.call_args.args[0]
            lsp_command = command[command.index("--lsp") + 1]
            server_type, _, executable = lsp_command.partition(":")
            assert server_type == "ty"
            assert Path(executable) == binary
        finally:
            server.stop()


def test_any_lsp_server_running():
    # Test any_lsp_server_running function
    config: MarimoConfig = merge_default_config(
        {
            "completion": {
                "copilot": True,
                "activate_on_typing": True,
                "signature_hint_on_typing": False,
            },
            "language_servers": {"pylsp": {"enabled": False}},
        }
    )
    assert any_lsp_server_running(config) is True

    config: MarimoConfig = merge_default_config(
        {
            "completion": {
                "copilot": False,
                "activate_on_typing": True,
                "signature_hint_on_typing": False,
            },
            "language_servers": {"pylsp": {"enabled": True}},
        }
    )
    assert any_lsp_server_running(config) is True

    config: MarimoConfig = merge_default_config(
        {
            "completion": {
                "copilot": False,
                "activate_on_typing": True,
                "signature_hint_on_typing": False,
            },
            "language_servers": {"pylsp": {"enabled": False}},
        }
    )
    assert any_lsp_server_running(config) is False

    config: MarimoConfig = merge_default_config(
        {
            "completion": {
                "copilot": False,
                "activate_on_typing": True,
                "signature_hint_on_typing": False,
            },
            "language_servers": {},  # default is false
        }
    )
    assert any_lsp_server_running(config) is False

    config: MarimoConfig = merge_default_config(
        {
            "completion": {
                "copilot": False,
                "activate_on_typing": True,
                "signature_hint_on_typing": True,
            },
            "language_servers": {},  # default is false
        }
    )
    assert any_lsp_server_running(config) is False
