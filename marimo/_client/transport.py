# Copyright 2026 Marimo. All rights reserved.
"""Send independent HTTP requests with the Python standard library.

A command owns its connection until the reply has been read.
"""

from __future__ import annotations

import asyncio
import http.client
import socket
from collections.abc import AsyncIterator, Callable
from contextlib import (
    AbstractAsyncContextManager,
    ExitStack,
    asynccontextmanager,
    suppress,
)
from dataclasses import dataclass, field
from threading import Event
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from urllib.parse import SplitResult


@dataclass(frozen=True)
class Request:
    """A host request with the full API URL and authentication headers."""

    method: str
    url: SplitResult = field(repr=False)
    headers: dict[str, str] = field(repr=False)
    body: bytes | None = field(default=None, repr=False)


@dataclass(frozen=True)
class Response:
    """The HTTP status, content type and body of a reply."""

    status: int
    content_type: str
    content: bytes = b""

    @property
    def media_type(self) -> str:
        return self.content_type.partition(";")[0].strip().lower()


Transport = Callable[[Request], AbstractAsyncContextManager[Response]]
HTTP_ERRORS = (OSError, http.client.HTTPException)


@asynccontextmanager
async def send(request: Request) -> AsyncIterator[Response]:
    """Open one connection, without following redirects or replaying a request."""
    url = request.url
    stack = ExitStack()
    stopped = Event()
    sock: socket.socket | None = None

    def connect() -> http.client.HTTPResponse:
        nonlocal sock
        assert url.hostname is not None
        cls = (
            http.client.HTTPSConnection
            if url.scheme == "https"
            else http.client.HTTPConnection
        )
        conn = cls(url.hostname, url.port, timeout=5)
        stack.callback(conn.close)
        conn.connect()
        sock = conn.sock
        if stopped.is_set():
            raise ConnectionAbortedError
        target = url.path + ("?" + url.query if url.query else "")
        conn.request(request.method, target, request.body, request.headers)
        return stack.enter_context(conn.getresponse())

    def command() -> Response:
        with stack:
            reply = connect()
            return Response(
                reply.status, reply.getheader("Content-Type", ""), reply.read()
            )

    def interrupt() -> None:
        # Cancelling a coroutine doesn't wake a worker blocked in recv().
        stopped.set()
        if sock is not None:
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

    try:
        response = await asyncio.to_thread(command)
    except asyncio.CancelledError:
        interrupt()
        raise
    yield response
