# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import io
import json
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import msgspec
import websockets.sync.client

from marimo._cli.pair.client import execute, open_response

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Generator

    from starlette.responses import StreamingResponse
    from starlette.types import Receive, Scope, Send
    from websockets.sync.client import ClientConnection

    from marimo._cli.pair.client import EventStream, HostEndpoint
    from marimo._server.scratchpad import ScratchCellListener


def _run_gated_server() -> None:
    """Gate the same HTTP and listener boundaries on both sides of the fix."""
    import asyncio
    from contextvars import ContextVar
    from unittest.mock import patch

    from starlette.datastructures import Headers
    from starlette.responses import StreamingResponse

    from marimo._cli.cli import main
    from marimo._server import scratchpad
    from marimo._server.scratchpad import ScratchCellListener
    from marimo._session import session

    current = ContextVar("test_request", default="")
    respond = StreamingResponse.__call__
    stream = ScratchCellListener.stream

    def mark(name: str, phase: str) -> None:
        Path(f"{name}.{phase}").touch()

    def hold(name: str) -> bool:
        return Path(f"{name}.hold").exists()

    class ScratchpadLock(asyncio.Lock):
        async def acquire(self) -> Literal[True]:
            name = current.get()
            if name and self.locked():
                # Signal only after acquire() has queued this request.
                asyncio.get_running_loop().call_soon(mark, name, "waiting")
            return await super().acquire()

    async def response(
        self: StreamingResponse, scope: Scope, receive: Receive, send: Send
    ) -> None:
        name = Headers(scope=scope).get("x-test-request")
        if not name:
            return await respond(self, scope, receive, send)
        token = current.set(name)
        try:
            await respond(self, scope, receive, send)
        finally:
            current.reset(token)
            mark(name, "closed")

    async def gated(self: ScratchCellListener) -> AsyncGenerator[str, None]:
        name = current.get()
        if name:
            mark(name, "submitted")
        async for event in stream(self):
            yield event

    async def flush(delay: float) -> None:
        # Pause inside the listener before it drains trailing console events.
        name = current.get()
        if name and hold(name):
            mark(name, "flushing")
            await asyncio.to_thread(
                wait_for_path, Path(f"{name}.release"), timeout=15
            )

        else:
            await asyncio.sleep(delay)

    with (
        patch.object(scratchpad, "asyncio", wraps=asyncio) as clock,
        patch.object(session, "asyncio", wraps=asyncio) as session_asyncio,
        patch.object(StreamingResponse, "__call__", response),
        patch.object(ScratchCellListener, "stream", gated),
    ):
        clock.sleep = flush
        session_asyncio.Lock = ScratchpadLock
        main(prog_name="marimo")


def wait_for_path(path: Path, *, timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        assert time.monotonic() < deadline, f"Timed out waiting for {path}"
        time.sleep(0.01)


def emit_agent_message(
    host: HostEndpoint,
    notebook_id: str,
    message: object,
    *,
    to: str | None = None,
) -> None:
    request = urllib.request.Request(
        f"{host.url}/notebooks/{notebook_id}/emit",
        method="POST",
        data=msgspec.json.encode(
            {
                "type": "marimo.agents.message.v1",
                "data": {"message": message, "to": to},
            }
        ),
        headers={
            "Authorization": f"Bearer {host.token}",
            "Content-Type": "application/json",
            "Idempotency-Key": str(uuid.uuid4()),
        },
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        assert response.status == 204


@dataclass(frozen=True)
class PairTestServer:
    url: str
    session_id: str
    stable_session_id: str
    notebook_id: str
    _process: subprocess.Popen[bytes]
    _websocket: ClientConnection
    _stderr_path: Path
    _token: str | None = None

    def run_cell(self, code: str, *, session_id: str, token: str) -> str:
        result = execute(
            url=self.url,
            session_id=session_id,
            token=token,
            code=code,
            stdout=io.StringIO(),
            stderr=io.StringIO(),
            stream=False,
        )
        assert result.success, (result.stdout, result.stderr, result.output)
        return result.stdout

    def open_execute(self, code: str, *, name: str) -> EventStream:
        return open_response(
            method="POST",
            url=f"{self.url}/api/kernel/execute",
            headers={
                **self._headers,
                "Content-Type": "application/json",
                "Marimo-Client": "marimo-pair-execute",
                "Marimo-Stable-Session-Id": self.stable_session_id,
                "X-Test-Request": name,
            },
            body=json.dumps({"code": code}).encode(),
            read_timeout=15,
        )

    def post(self, path: str, body: dict[str, object]) -> str:
        request = urllib.request.Request(
            f"{self.url}{path}",
            method="POST",
            data=json.dumps(body).encode(),
            headers={
                **self._headers,
                "Content-Type": "application/json",
                "Marimo-Session-Id": self.session_id,
                "Idempotency-Key": uuid.uuid4().hex,
            },
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.read().decode()

    @property
    def _headers(self) -> dict[str, str]:
        return (
            {"Authorization": f"Bearer {self._token}"} if self._token else {}
        )

    def wait_for_kernel(
        self,
        state: str,
        *,
        timeout: float = 10.0,
    ) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                raise RuntimeError(
                    "marimo server exited with code "
                    f"{self._process.returncode}:\n{_tail(self._stderr_path)}"
                )
            request = urllib.request.Request(
                f"{self.url}/api/kernel/status",
                headers={
                    **self._headers,
                    "Marimo-Session-Id": self.session_id,
                },
            )
            try:
                with urllib.request.urlopen(request, timeout=1) as response:
                    current = json.load(response)["state"]
                if current == state:
                    return
            except (OSError, KeyError, ValueError):
                pass
            time.sleep(0.05)
        raise TimeoutError(
            f"kernel did not become {state!r} within {timeout}s"
        )

    def close(self) -> None:
        try:
            request = urllib.request.Request(
                f"{self.url}/api/kernel/restart_session",
                method="POST",
                data=b"{}",
                headers={
                    **self._headers,
                    "Content-Type": "application/json",
                    "Marimo-Session-Id": self.session_id,
                },
            )
            with urllib.request.urlopen(request, timeout=5):
                pass
        except OSError:
            pass
        try:
            self._websocket.close()
        except OSError:
            pass
        _stop_process(self._process)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port


def _tail(path: Path) -> str:
    try:
        return path.read_text(errors="replace")[-4000:]
    except OSError:
        return ""


def _wait_for_server(
    url: str,
    process: subprocess.Popen[bytes],
    stderr_path: Path,
    *,
    timeout: float = 15.0,
    token: str | None = None,
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                f"marimo server exited with code {process.returncode}:\n"
                f"{_tail(stderr_path)}"
            )
        try:
            request = urllib.request.Request(
                url,
                headers={"Authorization": f"Bearer {token}"} if token else {},
            )
            with urllib.request.urlopen(request, timeout=1):
                return
        except OSError:
            time.sleep(0.05)
    raise TimeoutError(
        f"marimo server at {url} did not start in {timeout}s:\n"
        f"{_tail(stderr_path)}"
    )


def _wait_for_kernel_ready(
    websocket: ClientConnection,
    *,
    timeout: float = 10.0,
) -> str:
    deadline = time.monotonic() + timeout
    notebook_id: str | None = None
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("kernel did not become ready")
        event = json.loads(websocket.recv(timeout=remaining))
        if event["event"] == "notebook":
            notebook_id = event["data"]["notebook"]["id"]
        if event["event"] != "marimo":
            continue
        message = event["data"]["marimo"]
        if message["op"] == "kernel-ready":
            # The host publishes notebook identity before kernel-ready.
            assert isinstance(notebook_id, str), "Missing notebook snapshot"
            return notebook_id


def _stop_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _start_server(
    notebook: Path,
    stderr_path: Path,
    *,
    token: str | None,
    base_url: str,
    skew_protection: bool,
    gate_execution: bool,
    attempts: int = 3,
) -> tuple[subprocess.Popen[bytes], str]:
    for attempt in range(attempts):
        port = _free_port()
        with stderr_path.open("wb") as stderr_file:
            process = subprocess.Popen(
                [
                    sys.executable,
                    *(
                        [
                            "-c",
                            (
                                "import runpy, sys; "
                                "runpy.run_path(sys.argv.pop(1))['_run_gated_server']()"
                            ),
                            str(Path(__file__).resolve()),
                        ]
                        if gate_execution
                        else ["-m", "marimo"]
                    ),
                    "edit",
                    str(notebook),
                    "--headless",
                    *(
                        ["--token-password", token]
                        if token
                        else ["--no-token"]
                    ),
                    *([] if skew_protection else ["--no-skew-protection"]),
                    "--base-url",
                    base_url,
                    "--port",
                    str(port),
                ],
                stdout=subprocess.DEVNULL,
                stderr=stderr_file,
                cwd=notebook.parent,
            )
        url = f"http://127.0.0.1:{port}{base_url}"
        try:
            _wait_for_server(url, process, stderr_path, token=token)
        except RuntimeError:
            _stop_process(process)
            if attempt + 1 == attempts:
                raise
            continue
        return process, url
    raise AssertionError("server start attempts must be positive")


@contextmanager
def pair_test_server(
    tmp_path: Path,
    *,
    token: str | None = None,
    base_url: str = "",
    skew_protection: bool = False,
    gate_execution: bool = False,
) -> Generator[PairTestServer, None, None]:
    notebook = tmp_path / "pair-integration.py"
    notebook.write_text("import marimo\napp = marimo.App()\n")
    stderr_path = tmp_path / "marimo-stderr.log"

    process, url = _start_server(
        notebook,
        stderr_path,
        token=token,
        base_url=base_url,
        skew_protection=skew_protection,
        gate_execution=gate_execution,
    )
    try:
        session_id = f"pair_{uuid.uuid4().hex[:8]}"
        websocket = websockets.sync.client.connect(
            f"{url.replace('http://', 'ws://', 1)}/ws?session_id={session_id}",
            open_timeout=5,
            # Gated tests can emit a burst of events before they read them.
            **({"max_queue": None} if gate_execution else {}),
            additional_headers={"Authorization": f"Bearer {token}"}
            if token
            else {},
        )
        notebook_id = _wait_for_kernel_ready(websocket)
        request = urllib.request.Request(
            f"{url}/api/sessions",
            headers={"Authorization": f"Bearer {token}"} if token else {},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            sessions = json.load(response)
        assert sessions[session_id]["notebook_id"] == notebook_id
        stable_session_id = sessions[session_id]["session_id"]
        server = PairTestServer(
            url=url,
            session_id=session_id,
            stable_session_id=stable_session_id,
            notebook_id=notebook_id,
            _process=process,
            _websocket=websocket,
            _stderr_path=stderr_path,
            _token=token,
        )
        try:
            yield server
        finally:
            server.close()
    finally:
        _stop_process(process)
