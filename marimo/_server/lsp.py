# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import os
import secrets
import shutil
import signal
import socket
import subprocess
import time
from abc import ABC, abstractmethod
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from msgspec import UNSET

from marimo import _loggers
from marimo._cli.install_hints import get_install_hint
from marimo._config.config_schema import LanguageServersConfig, MarimoConfig
from marimo._config.manager import MarimoConfigManager
from marimo._config.settings import GLOBAL_SETTINGS
from marimo._dependencies.dependencies import DependencyManager
from marimo._messaging.notification import AlertNotification
from marimo._server.models.lsp import (
    LspHealthResponse,
    LspRestartResponse,
    LspServerHealth,
    LspServerId,
    LspServerStatus,
)
from marimo._tracer import server_tracer
from marimo._utils.asyncio_utils import supervised_task
from marimo._utils.net import find_free_port
from marimo._utils.paths import marimo_package_path
from marimo._utils.platform import is_windows

if TYPE_CHECKING:
    from collections.abc import Callable

LOGGER = _loggers.marimo_logger()

_PORT_ALLOCATION_COOLDOWN_SECONDS = 30.0


class LspServer(ABC):
    port: int | None
    id: str

    @cached_property
    def auth_token(self) -> str:
        # This credential stays between the proxy and its child process.
        return secrets.token_urlsafe(32)

    @property
    def url(self) -> str | None:
        """`None` until a port is assigned."""
        return (
            f"http://127.0.0.1:{self.port}" if self.port is not None else None
        )

    @abstractmethod
    async def start(self) -> AlertNotification | None:
        pass

    @abstractmethod
    def stop(self) -> None:
        pass

    @abstractmethod
    def is_running(self) -> bool:
        pass

    @abstractmethod
    async def get_health(self) -> LspHealthResponse:
        pass

    @abstractmethod
    async def restart(
        self, server_ids: list[LspServerId] | None = None
    ) -> LspRestartResponse:
        pass


class BaseLspServer(LspServer):
    log_file_name: str | None = None

    def __init__(self, port: int | Callable[[], int] | None) -> None:
        """`port` is either fixed or allocated on each start."""
        self._allocate_port = port if callable(port) else None
        self.port = None if callable(port) else port
        self._port_error: str | None = None
        self._port_cooldown_until = 0.0  # Monotonic timestamp
        self.process: subprocess.Popen[str] | None = None
        self._health_check_task: asyncio.Task[None] | None = None
        self._startup_failed = False
        self._started_at: float | None = None  # Unix timestamp
        self._start_lock = asyncio.Lock()
        self._last_validation_error: str | None = None
        self.log_file = _loggers.get_log_directory() / (
            self.log_file_name or f"{self.id}.log"
        )

    @server_tracer.start_as_current_span("lsp_server.start")
    async def start(self) -> AlertNotification | None:
        # Use lock to prevent race conditions when start() is called concurrently
        # (e.g., user rapidly toggles LSP settings)
        async with self._start_lock:
            return await self._start_internal()

    async def _start_internal(self) -> AlertNotification | None:
        if self.process is not None:
            LOGGER.debug("LSP server already started")
            return None

        # Validation could be expensive, so we run it in a thread
        validation_msg = await asyncio.to_thread(self.validate_requirements)
        if validation_msg is not True:
            # Keep retrying, but only notify once for the same missing dependency.
            if validation_msg == self._last_validation_error:
                return None
            self._last_validation_error = validation_msg
            LOGGER.error(
                f"Cannot start {self.id} LSP server: {validation_msg}"
            )
            return self.missing_binary_alert()
        self._last_validation_error = None

        # Proxy retries would otherwise rescan for a port on every attempt.
        if time.monotonic() < self._port_cooldown_until:
            return None

        port_error = self._assign_port()
        if port_error is not None:
            self._port_cooldown_until = (
                time.monotonic() + _PORT_ALLOCATION_COOLDOWN_SECONDS
            )
            if port_error == self._port_error:
                return None
            self._port_error = port_error
            LOGGER.error(port_error)
            return self._startup_failed_alert(port_error)
        self._port_error = None

        cmd = None
        try:
            LOGGER.info(f"Starting LSP {self.id} at port {self.port}")
            cmd = self.get_command()

            # Empty command means the server is not enabled
            if not cmd:
                return None

            LOGGER.debug("... running command: %s", cmd)
            self.process = subprocess.Popen(  # noqa: ASYNC220
                cmd,
                # only show stdout when in development
                stdout=subprocess.PIPE
                if GLOBAL_SETTINGS.DEVELOPMENT_MODE
                else subprocess.DEVNULL,
                # Capture stderr to diagnose startup failures
                # but subprocess.PIPE in Windows breaks the lsp-server
                stderr=subprocess.DEVNULL if is_windows() else subprocess.PIPE,
                stdin=None,
                text=True,
                env={**os.environ, "MARIMO_LSP_TOKEN": self.auth_token},
                # Create a new process group so we can kill the entire
                # tree (parent + children) on shutdown. Without this,
                # child processes (e.g. copilot language-server.cjs)
                # survive after the parent node process is terminated.
                start_new_session=not is_windows(),
            )

            LOGGER.debug(
                "... process return code (`None` means still running): %s",
                self.process.returncode,
            )

            if (
                self.process.returncode is not None
                and self.process.returncode != 0
            ):
                # Process failed immediately - read stderr to diagnose
                stderr_output = await self._read_stderr_output(
                    fallback="No error output available"
                )
                LOGGER.error(
                    f"{self.id} LSP server failed to start with return code {self.process.returncode}"
                )
                LOGGER.error(f"Command: {' '.join(cmd)}")
                LOGGER.error(f"Error output: {stderr_output}")

                return self._startup_failed_alert(
                    f"The {self.id} server crashed on startup. Check {self.log_file} for details. Error: {stderr_output[:200]}"
                )

            LOGGER.info(f"Started LSP {self.id} at port {self.port}")
            self._started_at = time.time()

            # Wait briefly for the server port to accept connections.
            # This avoids races where the websocket proxy connects right
            # after startup but before the process is listening.
            is_ready = await self._wait_until_ready()
            if not is_ready:
                if not self.is_running():
                    stderr_output = await self._read_stderr_output(
                        fallback="No error output available"
                    )
                    LOGGER.error(
                        f"{self.id} LSP server exited before becoming ready."
                    )
                    LOGGER.error(f"Command: {' '.join(cmd)}")
                    LOGGER.error(f"Error output: {stderr_output}")
                    return self._startup_failed_alert(
                        f"The {self.id} server exited before it was ready. "
                        f"Check {self.log_file} for details. "
                        f"Error: {stderr_output[:200]}"
                    )
                LOGGER.warning(
                    "%s LSP server did not become ready within startup timeout.",
                    self.id,
                )

            # Start health monitoring in background
            if (
                self._health_check_task is None
                or self._health_check_task.done()
            ):
                self._health_check_task = supervised_task(
                    self._monitor_process_health(),
                    name=f"lsp.health.{self.id}",
                )

        except Exception as e:
            cmd_str = " ".join(cmd or [])
            LOGGER.error(
                f"Failed to start {self.id} language server ({cmd_str}), got error: {e}",
            )
            self.process = None

        return None

    def _assign_port(self) -> str | None:
        """Returns an error message if no port could be allocated."""
        if self._allocate_port is None:
            return None
        # Release the previous port so the allocator may hand it out again.
        self.port = None
        try:
            self.port = self._allocate_port()
        except (RuntimeError, OSError) as exc:
            return f"Could not allocate a loopback port for {self.id}: {exc}"
        return None

    @property
    def assigned_port(self) -> int:
        if self.port is None:
            raise RuntimeError(f"No port is assigned to {self.id}")
        return self.port

    def _startup_failed_alert(self, description: str) -> AlertNotification:
        return AlertNotification(
            title=f"{self.id} LSP server failed to start",
            description=description,
            variant="danger",
        )

    async def _read_stderr_output(self, fallback: str = "") -> str:
        process = self.process
        if process is None or process.stderr is None:
            return fallback
        try:
            return await asyncio.to_thread(process.stderr.read)
        except Exception:
            return fallback

    async def _wait_until_ready(
        self, timeout_seconds: float = 5.0, poll_seconds: float = 0.1
    ) -> bool:
        start_time = time.monotonic()
        while (time.monotonic() - start_time) < timeout_seconds:
            if not self.is_running():
                return False
            is_responsive, _ = await self.ping(timeout_ms=500)
            if is_responsive:
                return True
            await asyncio.sleep(poll_seconds)
        return False

    def is_running(self) -> bool:
        if self.process is None:
            return False
        # check if the process is still running
        self.process.poll()
        # returncode is None when process is running, set when it exits
        return self.process.returncode is None

    def has_failed(self) -> bool:
        """Check if the LSP server has failed to start or crashed."""
        return (
            self._startup_failed
            or self._port_error is not None
            or (
                self.process is not None
                and self.process.returncode is not None
                and self.process.returncode != 0
            )
        )

    async def ping(
        self, timeout_ms: float = 5000
    ) -> tuple[bool, float | None]:
        """
        Send an active health ping to verify server responsiveness.

        Returns (is_responsive, response_time_ms).
        Uses TCP socket connection check to verify the server port is listening.
        """
        if not self.is_running():
            return False, None

        start = time.monotonic()
        try:
            # Run socket connection in thread to avoid blocking
            loop = asyncio.get_running_loop()
            result = await loop.run_in_executor(
                None, self._tcp_ping, timeout_ms
            )
            elapsed_ms = (time.monotonic() - start) * 1000
            return result, elapsed_ms if result else None
        except Exception:
            return False, None

    def _tcp_ping(self, timeout_ms: float) -> bool:
        """Attempt TCP connection to check if server is listening."""
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout_ms / 1000)
            result = sock.connect_ex(("127.0.0.1", self.assigned_port))
            sock.close()
            return result == 0
        except Exception:
            return False

    async def restart_server(self) -> AlertNotification | None:
        """Stop and restart this LSP server."""
        # A concurrent start could report a failure before we do, and we would
        # then suppress it as a duplicate.
        async with self._start_lock:
            self._last_validation_error = None
            self._port_error = None
            self._port_cooldown_until = 0.0
            self._startup_failed = False
            self._started_at = None
            self.stop()
            await asyncio.sleep(0.5)  # Brief delay for cleanup
            return await self._start_internal()

    def _get_status(self) -> LspServerStatus:
        """Determine the current status of the server."""
        if self.has_failed():
            return "crashed"
        if not self.is_running():
            return "stopped"
        # Process is running - will need to check responsiveness externally
        return "running"

    async def server_health(self) -> LspServerHealth:
        is_running = self.is_running()

        # Determine server status
        server_status: LspServerStatus
        last_ping_ms: float | None = None

        if self.has_failed():
            server_status = "crashed"
        elif not is_running:
            server_status = "stopped"
        else:
            # Process is running - check responsiveness
            is_responsive, last_ping_ms = await self.ping()
            server_status = "running" if is_responsive else "unresponsive"

        return LspServerHealth(
            server_id=LspServerId(self.id),
            status=server_status,
            port=self.port,
            last_ping_ms=last_ping_ms,
            started_at=self._started_at,
            error=self._port_error,
        )

    async def get_health(self) -> LspHealthResponse:
        """Get health status of this single LSP server."""
        server_health = await self.server_health()

        status: Literal["healthy", "degraded", "unhealthy"]
        if server_health.status == "running":
            status = "healthy"
        else:
            status = "unhealthy"

        return LspHealthResponse(status=status, servers=[server_health])

    async def restart(
        self, server_ids: list[LspServerId] | None = None
    ) -> LspRestartResponse:
        """Restart this LSP server if requested."""
        sid = LspServerId(self.id)
        # If server_ids specified and this server not in list, skip
        if server_ids is not None and self.id not in server_ids:
            return LspRestartResponse(success=True, restarted=[], errors={})

        try:
            alert = await self.restart_server()
            if alert:
                return LspRestartResponse(
                    success=False,
                    restarted=[],
                    errors={sid: alert.description},
                )
            return LspRestartResponse(success=True, restarted=[sid], errors={})
        except Exception as e:
            return LspRestartResponse(
                success=False, restarted=[], errors={sid: str(e)}
            )

    async def _monitor_process_health(self) -> None:
        """Monitor the LSP process health and log if it crashes."""
        if self.process is None:
            return

        try:
            # Wait a bit to let the process fully initialize
            await asyncio.sleep(2)

            # Wait for the process to exit (non-blocking via executor)
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, self.process.wait)

            # Process has exited - check if it was expected
            if self.process and self.process.returncode is not None:
                # Try to read any remaining stderr.
                # Note: stderr might be empty if already consumed during wait().
                stderr_output = await self._read_stderr_output()

                LOGGER.error(
                    f"{self.id} LSP server crashed unexpectedly with exit code {self.process.returncode}. Check {self.log_file} for details."
                )
                if stderr_output:
                    LOGGER.error(f"stderr: {stderr_output}")

                self._startup_failed = True

        except asyncio.CancelledError:
            # Task was cancelled, this is normal during shutdown
            # Re-raise to properly complete the cancellation
            raise
        except Exception as e:
            LOGGER.error(f"Error monitoring {self.id} LSP health: {e}")

    def _signal_process_tree(self, sig: signal.Signals) -> None:
        """Send a signal to the process and all its children.

        On Unix/macOS we started the subprocess in its own session
        (start_new_session=True) so we can signal the whole process group
        with os.killpg(). This ensures child processes like the copilot
        language-server.cjs are cleaned up on shutdown.
        """
        if self.process is None:
            LOGGER.warning(
                "LSP server not running, cannot signal process tree"
            )
            return

        try:
            pgid = os.getpgid(self.process.pid)
            os.killpg(pgid, sig)
        except ProcessLookupError:
            # Process or process group already exited; nothing to do.
            return
        except PermissionError:
            # We can't signal the group; fall back to signalling
            # the direct child only.
            if sig == signal.SIGKILL:
                self.process.kill()
            else:
                self.process.terminate()

    def _close_pipes(self) -> None:
        """Close stdout/stderr pipes to unblock the child process.

        If the child is writing to a pipe whose buffer is full, it will
        block forever.  Closing the parent's end of the pipe lets the
        child receive EPIPE/SIGPIPE so it can exit, and prevents
        process.wait() from deadlocking.
        """
        if self.process is None:
            return
        for stream in (self.process.stdout, self.process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass

    def _begin_stop(self) -> None:
        """Send termination signal and close pipes.

        Call this on every server *before* calling _finish_stop() so that
        all servers receive SIGTERM concurrently and the wait timeouts
        don't stack up.
        """
        # Cancel health monitoring task
        if (
            self._health_check_task is not None
            and not self._health_check_task.done()
        ):
            self._health_check_task.cancel()

        if self.process is not None:
            LOGGER.debug("Stopping LSP server at port %s", self.port)

            if is_windows():
                self.process.terminate()
            else:
                self._signal_process_tree(signal.SIGTERM)

            # Close pipes so the child doesn't block writing to a full
            # pipe buffer, which would prevent it from exiting and cause
            # wait() to deadlock (see Python subprocess docs).
            self._close_pipes()

    def _finish_stop(self) -> None:
        """Wait for the process to exit, force-killing if needed.

        Must be called after _begin_stop().
        """
        if self.process is None:
            LOGGER.debug("LSP server not running")
            return

        try:
            self.process.wait(timeout=2)
            LOGGER.debug("LSP server stopped gracefully")
        except subprocess.TimeoutExpired:
            # Force kill if process doesn't respond to terminate
            LOGGER.warning("LSP server did not stop gracefully, forcing kill")
            if is_windows():
                self.process.kill()
            else:
                self._signal_process_tree(signal.SIGKILL)
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                LOGGER.error("Failed to kill LSP server process")
        self.process = None

    def stop(self) -> None:
        self._begin_stop()
        self._finish_stop()

    def validate_requirements(self) -> str | Literal[True]:
        raise NotImplementedError()

    def get_command(self) -> list[str]:
        raise NotImplementedError()

    def missing_binary_alert(self) -> AlertNotification:
        raise NotImplementedError()


class CopilotLspServer(BaseLspServer):
    id = "copilot"

    log_file_name = "github-copilot-lsp.log"

    def validate_requirements(self) -> str | Literal[True]:
        if not DependencyManager.which("node"):
            return "node.js binary is missing. Install node at https://nodejs.org/."

        # Check Node.js version
        try:
            result = subprocess.run(
                ["node", "--version"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode == 0:
                version_str = result.stdout.strip()
                version_str = version_str.removeprefix(
                    "v"
                )  # Remove 'v' prefix

                # Parse major version
                major_version = int(version_str.split(".")[0])
                if major_version < 20:
                    return (
                        f"Node.js version {version_str} is too old. "
                        "GitHub Copilot requires Node.js version 20 or higher. "
                        "Please upgrade at https://nodejs.org/."
                    )
            else:
                # Fail open: If the node version check fails we don't want to not start the server.
                # If it fails again, the user will be alerted again.
                LOGGER.info(
                    "Failed to get Node.js version, stderr: %s", result.stderr
                )
        except Exception as e:
            # Fail open: If the node version check fails we don't want to not start the server.
            # If it fails again, the user will be alerted again.
            LOGGER.info("Failed to check Node.js version: %s", e)

        return True

    def _lsp_dir(self) -> Path:
        lsp_dir = marimo_package_path() / "_lsp"
        return Path(lsp_dir)

    def _lsp_bin(self) -> Path:
        return self._lsp_dir() / "index.cjs"

    def get_command(self) -> list[str]:
        lsp_bin = self._lsp_bin()
        # Check if the LSP binary exists
        if not lsp_bin.exists():
            # Only debug since this may not exist in conda environments
            LOGGER.debug("LSP binary not found at %s", lsp_bin)
            return []

        copilot_bin = self._lsp_dir() / "copilot" / "language-server.cjs"

        # Use typed format to avoid quoting issues: copilot:<binary_path>
        copilot_command = f"copilot:{copilot_bin}"

        return [
            "node",
            str(lsp_bin),
            "--port",
            str(self.assigned_port),
            "--lsp",
            copilot_command,
            "--log-file",
            str(self.log_file),
        ]

    def missing_binary_alert(self) -> AlertNotification:
        return AlertNotification(
            title="GitHub Copilot: Connection Error",
            description="<span><a class='hyperlink' href='https://docs.marimo.io/getting_started/index.html#github-copilot'>Install Node.js</a> to use copilot.</span>",
            variant="danger",
        )


class PyLspServer(BaseLspServer):
    """Python Language Server Protocol implementation using python-lsp-server (pylsp).

    Common issues and solutions:
    - If pylsp fails to start, check ~/.cache/marimo/logs/pylsp.log for errors
    - Version conflicts between jedi and python-lsp-server can cause failures
    - If autocomplete doesn't work, try disabling pylsp in Settings > Editor > Language Servers
    - When pylsp is disabled, marimo falls back to Jedi for completions
    """

    id = "pylsp"

    async def _start_internal(self) -> AlertNotification | None:
        # pylsp is not required, so we don't want to alert or fail if it is not installed
        if not DependencyManager.pylsp.has():
            LOGGER.info(
                "pylsp is not installed. Skipping LSP server. "
                f"Install with: {get_install_hint('python-lsp-server')}"
            )
            return None
        return await super()._start_internal()

    def validate_requirements(self) -> str | Literal[True]:
        if not DependencyManager.pylsp.has():
            return (
                "pylsp is missing. Install it with "
                f"`{get_install_hint('python-lsp-server')}`."
            )

        # Try actually running pylsp to validate it works
        import sys

        try:
            result = subprocess.run(
                [sys.executable, "-P", "-m", "pylsp", "--version"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if result.returncode != 0:
                error_msg = result.stderr or result.stdout or "Unknown error"
                return f"pylsp is installed but failed to run: {error_msg}. Check for dependency conflicts (e.g., jedi version compatibility)."
            return True
        except subprocess.TimeoutExpired:
            return "pylsp command timed out. The server may be unresponsive."
        except Exception as e:
            return f"Failed to validate pylsp: {e}"

    def get_command(self) -> list[str]:
        import sys

        return [
            sys.executable,
            "-P",
            "-m",
            "marimo._server._pylsp",
            "--port",
            str(self.assigned_port),
            "--log-file",
            str(self.log_file),
        ]

    def missing_binary_alert(self) -> AlertNotification:
        return AlertNotification(
            title="Python LSP: Connection Error",
            description=f"<span><a class='hyperlink' href='https://github.com/python-lsp/python-lsp-server'>Install python-lsp-server</a> for Python language support. If already installed, check {self.log_file} or disable pylsp in Settings > Editor > Language Servers.</span>",
            variant="danger",
        )


class BasedpyrightServer(BaseLspServer):
    id = "basedpyright"

    log_file_name = "basedpyright-lsp.log"

    async def _start_internal(self) -> AlertNotification | None:
        # basedpyright is not required, so we don't want to alert or fail if it is not installed
        if not DependencyManager.basedpyright.has():
            LOGGER.debug("basedpyright is not installed. Skipping LSP server.")
            return None
        return await super()._start_internal()

    def validate_requirements(self) -> str | Literal[True]:
        if not DependencyManager.basedpyright.has():
            return (
                "basedpyright is missing. Install it with "
                f"`{get_install_hint('basedpyright')}`."
            )

        if not DependencyManager.which("node"):
            return "node.js binary is missing. Install node at https://nodejs.org/."

        return True

    def get_command(self) -> list[str]:
        lsp_bin = marimo_package_path() / "_lsp" / "index.cjs"

        return [
            "node",
            str(lsp_bin),
            "--port",
            str(self.assigned_port),
            "--lsp",
            "basedpyright:basedpyright-langserver",
            "--log-file",
            str(self.log_file),
        ]

    def missing_binary_alert(self) -> AlertNotification:
        return AlertNotification(
            title="basedpyright: Connection Error",
            description="<span><a class='hyperlink' href='https://docs.basedpyright.com'>Install basedpyright</a> for type checking support.</span>",
            variant="danger",
        )


class TyServer(BaseLspServer):
    id = "ty"

    log_file_name = "ty-lsp.log"

    async def _start_internal(self) -> AlertNotification | None:
        # ty is not required, so we don't want to alert or fail if it is not installed
        if not (DependencyManager.ty.has() or DependencyManager.which("ty")):
            LOGGER.debug("ty is not installed. Skipping LSP server.")
            return None
        return await super()._start_internal()

    def validate_requirements(self) -> str | Literal[True]:
        if not (DependencyManager.ty.has() or DependencyManager.which("ty")):
            return (
                f"ty is missing. Install it with `{get_install_hint('ty')}`."
            )

        if not DependencyManager.which("node"):
            return "node.js binary is missing. Install node at https://nodejs.org/."

        return True

    def get_command(self) -> list[str]:
        lsp_bin = marimo_package_path() / "_lsp" / "index.cjs"

        # Use typed format to avoid quoting issues: ty:<binary_path>
        try:
            from ty.__main__ import find_ty_bin  # type: ignore

            ty_command = f"ty:{find_ty_bin()}"
        except ImportError:
            # Tools installed with `uv tool install` are only on PATH.
            ty_bin = shutil.which("ty")
            if ty_bin is None:
                raise FileNotFoundError(
                    "ty executable not found on PATH"
                ) from None
            ty_command = f"ty:{ty_bin}"

        return [
            "node",
            str(lsp_bin),
            "--port",
            str(self.assigned_port),
            "--lsp",
            ty_command,
            "--log-file",
            str(self.log_file),
        ]

    def missing_binary_alert(self) -> AlertNotification:
        return AlertNotification(
            title="Ty: Connection Error",
            description="<span><a class='hyperlink' href='https://github.com/astral-sh/ty'>Install ty</a> for type checking support.</span>",
            variant="danger",
        )


class PyreflyServer(BaseLspServer):
    id = "pyrefly"

    log_file_name = "pyrefly-lsp.log"

    async def _start_internal(self) -> AlertNotification | None:
        # Pyrefly is not required, so we don't want to alert or fail if it is not installed
        if not DependencyManager.pyrefly.has():
            LOGGER.debug("Pyrefly is not installed. Skipping LSP server.")
            return None
        return await super()._start_internal()

    def validate_requirements(self) -> str | Literal[True]:
        if not DependencyManager.pyrefly.has():
            return (
                "Pyrefly is missing. Install it with "
                f"`{get_install_hint('pyrefly')}`."
            )
        if not DependencyManager.which("node"):
            return "node.js binary is missing. Install node at https://nodejs.org/."
        return True

    def get_command(self) -> list[str]:
        from pyrefly.__main__ import get_pyrefly_bin  # type: ignore

        lsp_bin = marimo_package_path() / "_lsp" / "index.cjs"
        pyrefly_command = f"pyrefly:{get_pyrefly_bin()}"
        return [
            "node",
            str(lsp_bin),
            "--port",
            str(self.assigned_port),
            "--lsp",
            pyrefly_command,
            "--log-file",
            str(self.log_file),
        ]

    def missing_binary_alert(self) -> AlertNotification:
        return AlertNotification(
            title="Pyrefly: Connection Error",
            description="<span><a class='hyperlink' href='https://github.com/facebook/pyrefly'>Install pyrefly</a> for type checking support.</span>",
            variant="danger",
        )


class NoopLspServer(LspServer):
    port: int | None = None
    id: str = "noop"

    async def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def is_running(self) -> bool:
        return False

    async def get_health(self) -> LspHealthResponse:
        return LspHealthResponse(status="healthy", servers=[])

    async def restart(
        self, server_ids: list[LspServerId] | None = None
    ) -> LspRestartResponse:
        del server_ids  # Unused
        return LspRestartResponse(success=True, restarted=[], errors={})


class CompositeLspServer(LspServer):
    LANGUAGE_SERVERS = {
        "pylsp": PyLspServer,
        "basedpyright": BasedpyrightServer,
        "ty": TyServer,
        "pyrefly": PyreflyServer,
        "copilot": CopilotLspServer,
    }

    def __init__(
        self,
        config_reader: MarimoConfigManager,
        min_port: int,
        *,
        editor_port: int | None = None,
    ) -> None:
        self.config_reader = config_reader
        self.min_port = min_port
        self._editor_port = editor_port

        # NOTE: we construct all servers up front regardless of whether they are enabled
        # in order to properly mount them as Starlette routes.
        # Ports are allocated only when a server starts.
        self.servers: dict[str, BaseLspServer] = {
            server_name: server_constructor(self._allocate_port)
            for server_name, server_constructor in self.LANGUAGE_SERVERS.items()
        }

    def _allocate_port(self) -> int:
        reserved_ports = {
            port
            for port in (
                self._editor_port,
                *(s.port for s in self.servers.values()),
            )
            if port is not None
        }
        # Probing all interfaces can trigger the Windows firewall prompt.
        return find_free_port(
            self.min_port, addr="127.0.0.1", exclude=reserved_ports
        )

    def _is_enabled(self, config: MarimoConfig, server_name: str) -> bool:
        if server_name == "copilot":
            copilot = config.completion.copilot
            return copilot is True or copilot == "github"

        return _is_language_server_enabled(
            config.language_servers, server_name
        )

    async def start(self) -> AlertNotification | None:
        # .get_config() should not be cached, as it may be updated by the user
        config = self.config_reader.get_config()
        tasks: list[asyncio.Task[AlertNotification | None]] = []

        for server_name, server in self.servers.items():
            if not self._is_enabled(config, server_name):
                # We don't shut down the server if it is already running
                # in case the user wants to re-enable it
                continue
            # We call start again even for existing servers in case it failed
            # to start the first time (e.g. got new dependencies)
            tasks.append(asyncio.create_task(server.start()))

        # Start all servers in parallel
        results = await asyncio.gather(*tasks)
        alerts = [alert for alert in results if alert is not None]
        return alerts[0] if alerts else None

    def stop(self) -> None:
        # Signal all servers to stop first (send SIGTERM + close pipes)
        # so they shut down concurrently, then wait for each one.
        # This avoids stacking the per-server wait timeouts.
        for server in self.servers.values():
            server._begin_stop()
        for server in self.servers.values():
            server._finish_stop()

    def is_running(self) -> bool:
        return any(server.is_running() for server in self.servers.values())

    async def get_health(self) -> LspHealthResponse:
        """Get aggregated health status of all LSP servers."""
        config = self.config_reader.get_config()
        server_healths = await asyncio.gather(
            *(
                server.server_health()
                for server_id, server in self.servers.items()
                if self._is_enabled(config, server_id)
            )
        )

        # Determine aggregate status
        status: Literal["healthy", "degraded", "unhealthy"]
        if not server_healths:
            status = "healthy"  # No servers configured
        elif all(s.status == "running" for s in server_healths):
            status = "healthy"
        elif any(s.status == "running" for s in server_healths):
            status = "degraded"
        else:
            status = "unhealthy"

        return LspHealthResponse(status=status, servers=server_healths)

    async def restart(
        self, server_ids: list[LspServerId] | None = None
    ) -> LspRestartResponse:
        """Restart specified or failed LSP servers."""
        config = self.config_reader.get_config()
        restarted: list[LspServerId] = []
        errors: dict[LspServerId, str] = {}

        servers_to_restart: list[LspServerId] = []
        if server_ids is None:
            # Restart all failed/non-responsive servers
            for server_id, server in self.servers.items():
                if not self._is_enabled(config, server_id):
                    continue
                is_running = server.is_running()
                if server.has_failed():
                    servers_to_restart.append(LspServerId(server_id))
                elif is_running:
                    is_responsive, _ = await server.ping()
                    if not is_responsive:
                        servers_to_restart.append(LspServerId(server_id))
        else:
            servers_to_restart = server_ids

        for server_id in servers_to_restart:
            sid = LspServerId(server_id)
            if server_id not in self.servers:
                errors[sid] = f"Unknown server: {server_id}"
                continue

            server = self.servers[server_id]

            try:
                alert = await server.restart_server()
                if alert:
                    errors[sid] = alert.description
                else:
                    restarted.append(sid)
            except Exception as e:
                errors[sid] = str(e)

        return LspRestartResponse(
            success=len(errors) == 0,
            restarted=restarted,
            errors=errors,
        )


def _is_language_server_enabled(
    config: LanguageServersConfig, server_name: str
) -> bool:
    if server_name == "pylsp":
        return config.pylsp.enabled
    if server_name == "basedpyright":
        return (
            config.basedpyright is not UNSET
            and config.basedpyright.enabled is True
        )
    if server_name == "ty":
        return config.ty is not UNSET and config.ty.enabled is True
    if server_name == "pyrefly":
        return config.pyrefly is not UNSET and config.pyrefly.enabled is True
    return False


def any_lsp_server_running(config: MarimoConfig) -> bool:
    copilot_enabled = config.completion.copilot
    language_servers_enabled = any(
        _is_language_server_enabled(config.language_servers, name)
        for name in CompositeLspServer.LANGUAGE_SERVERS
    )
    return (copilot_enabled is not False) or language_servers_enabled
