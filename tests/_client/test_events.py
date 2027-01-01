# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from typing import TYPE_CHECKING
from urllib.parse import parse_qs

import pytest

from marimo._client import HostClient, ProtocolError, protocol
from marimo._client.transport import Request, Response

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


def stream(*chunks: bytes) -> nullcontext[Response]:
    async def read() -> AsyncIterator[bytes]:
        for chunk in chunks:
            yield chunk

    return nullcontext(
        Response(200, "text/event-stream; charset=utf-8", stream=read())
    )


async def test_resume_past_unknown_events() -> None:
    cursors: list[str | None] = []

    def handle(request: Request) -> nullcontext[Response]:
        cursors.append(request.headers.get("Last-Event-ID"))
        assert parse_qs(request.url.query)["run_id"] == ["r1"]
        if len(cursors) == 1:
            return stream(
                b": ping\r\nid: a\r",
                b"\nevent: ready\r\ndata: {\r\ndata: }\r\n\r\n",
                b"id: b\nevent: future\ndata: opaque\n\n",
            )
        return stream(
            b"event: reset\ndata: {}\n\nid: c\nevent: ready\ndata: {}\n\n"
        )

    async with HostClient.connect(
        "https://example.org",
        token="test",
        transport=handle,
    ) as host:
        async with host.notebook("n1").events(
            cursor="previous", run_id="r1"
        ) as events:
            assert await anext(events) == protocol.ReadyEvent(data={}, id="a")
            assert await anext(events) == protocol.ResetEvent(data={})
            assert await anext(events) == protocol.ReadyEvent(data={}, id="c")
        assert cursors == ["previous", "b"]


async def test_incomplete_snapshot_is_replaced() -> None:
    replies = iter(
        [
            b'event: host\ndata: {"host":{"operations":[]}}\n\n',
            b"id: 42\nevent: ready\ndata: {}\n\n",
        ]
    )

    def handle(request: Request) -> nullcontext[Response]:
        assert "Last-Event-ID" not in request.headers
        return stream(next(replies))

    async with HostClient.connect(
        "https://example.org",
        token="test",
        transport=handle,
    ) as host:
        async with host.events() as events:
            assert isinstance(await anext(events), protocol.HostEvent)
            assert await anext(events) == protocol.ResetEvent(data={})
            assert await anext(events) == protocol.ReadyEvent(data={}, id="42")


async def test_bad_event_stops_the_stream() -> None:
    async with HostClient.connect(
        "https://example.org",
        token="test",
        transport=lambda _: stream(b"event: notebook\ndata: {}\n\n"),
    ) as host:
        async with host.events() as events:
            with pytest.raises(ProtocolError):
                await anext(events)


async def test_cancelling_an_idle_stream_disconnects_the_reader() -> None:
    ready = asyncio.Event()
    disconnected = asyncio.Event()

    async def serve(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                b"Transfer-Encoding: chunked\r\n\r\n"
            )
            frame = b"id: 1\nevent: ready\ndata: {}\n\n"
            writer.write(b"%x\r\n" % len(frame) + frame + b"\r\n")
            await writer.drain()
            await reader.read()
            disconnected.set()
        finally:
            writer.close()

    async def listen() -> None:
        async with host.events() as events:
            assert isinstance(await anext(events), protocol.ReadyEvent)
            ready.set()
            await anext(events)

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        host = HostClient.connect(f"http://127.0.0.1:{port}", token="test")
        async with asyncio.timeout(5), asyncio.TaskGroup() as tasks:
            listener = tasks.create_task(listen())
            await ready.wait()
            listener.cancel()
            await disconnected.wait()
