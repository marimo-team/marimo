# Copyright 2026 Marimo. All rights reserved.
"""Follow changes to a host or notebook across HTTP connections.

A `ReadyEvent` marks the end of a snapshot or replay. Its ID and the
IDs of later events let the client resume after a disconnect.

Snapshot records have no IDs to resume from. If the connection drops
mid-snapshot, the client yields a `ResetEvent` and starts over. The
host can also send a reset if it no longer has the changes you missed.
"""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, aclosing, asynccontextmanager
from typing import TYPE_CHECKING, TypeVar, get_args

import msgspec

from marimo._client.request import (
    HttpSender,
    ProtocolError,
    TransportError,
    UnexpectedProblemError,
    decode_problem,
)
from marimo._client.transport import HTTP_ERRORS, Response
from marimo._core import protocol

if TYPE_CHECKING:
    from collections.abc import (
        AsyncGenerator,
        AsyncIterator,
        Awaitable,
        Callable,
        Sequence,
    )


_Event = TypeVar("_Event", bound=protocol.Event)
_EVENT_NAMES = {
    cls.__struct_config__.tag for cls in get_args(get_args(protocol.Event)[0])
}


def catalog_event(fields: dict[str, object]) -> protocol.CatalogStreamEvent:
    event: protocol.CatalogStreamEvent = msgspec.convert(
        fields, type=protocol.CatalogStreamEvent
    )
    return event


def notebook_event(fields: dict[str, object]) -> protocol.NotebookStreamEvent:
    event: protocol.NotebookStreamEvent = msgspec.convert(
        fields, type=protocol.NotebookStreamEvent
    )
    return event


async def _lines(chunks: AsyncIterator[bytes]) -> AsyncIterator[str]:
    """Split on CR, LF or CRLF, even across HTTP chunks."""
    pending = bytearray()
    after_cr = False
    async for chunk in chunks:
        if after_cr:
            chunk = chunk.removeprefix(b"\n")
        after_cr = chunk.endswith(b"\r")
        parts = (
            chunk.replace(b"\r\n", b"\n").replace(b"\r", b"\n").split(b"\n")
        )
        for part in parts[:-1]:
            pending.extend(part)
            try:
                yield pending.decode()
            except UnicodeDecodeError as exc:
                raise ProtocolError("Invalid UTF-8 in event stream") from exc
            pending.clear()
        pending.extend(parts[-1])


async def _frames(
    response: Response,
) -> AsyncIterator[tuple[str, str | None, str]]:
    """Keep IDs local to each frame. Snapshot records have no cursor."""
    name = ""
    cursor = None
    data: list[str] = []
    assert response.stream is not None
    async for line in _lines(response.stream):
        if not line:
            if data:
                yield name, cursor, "\n".join(data)
            name, cursor, data = "", None, []
            continue
        field, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if field == "event":
            name = value
        elif field == "id" and "\0" not in value:
            cursor = value
        elif field == "data":
            data.append(value)


@asynccontextmanager
async def subscribe(
    sender: HttpSender,
    path: str,
    decode: Callable[[dict[str, object]], _Event],
    *,
    kinds: Sequence[protocol.ObjectKind] | None,
    cursor: str | None,
    run_id: str | None = None,
) -> AsyncIterator[AsyncIterator[_Event | protocol.ResetEvent]]:
    """Open the subscription before yielding control to the caller."""
    params = {}
    if kinds is not None:
        if not kinds or isinstance(kinds, str):
            raise ValueError("Pass a nonempty sequence of event kinds")
        params["kinds"] = ",".join(kinds)
    if run_id is not None:
        params["run_id"] = run_id

    async with AsyncExitStack() as stack:

        async def connect(after: str | None) -> Response:
            headers = {"Accept": "text/event-stream"}
            if after is not None:
                headers["Last-Event-ID"] = after
            response = await stack.enter_async_context(
                sender.open(
                    "GET",
                    path,
                    params=params,
                    headers=headers,
                )
            )
            if response.status != 200:
                raise UnexpectedProblemError(decode_problem(response))
            if (
                response.media_type != "text/event-stream"
                or response.stream is None
            ):
                raise ProtocolError("Expected a server-sent event stream")
            return response

        try:
            response = await connect(cursor)
        except HTTP_ERRORS as exc:
            raise TransportError("Could not open the event stream") from exc
        async with aclosing(
            _follow(response, cursor, decode, connect, stack)
        ) as events:
            yield events


async def _follow(
    response: Response,
    cursor: str | None,
    decode: Callable[[dict[str, object]], _Event],
    connect: Callable[[str | None], Awaitable[Response]],
    stack: AsyncExitStack,
) -> AsyncGenerator[_Event | protocol.ResetEvent]:
    rebuilding = False
    failures = 0
    current: Response | None = response
    while True:
        cause: Exception | None = None
        try:
            if current is None:
                current = await connect(cursor)
            async for name, event_id, data in _frames(current):
                if event_id is not None:
                    cursor = event_id
                if name not in _EVENT_NAMES:
                    continue
                fields: dict[str, object] = {"event": name}
                if event_id is not None:
                    fields["id"] = event_id
                try:
                    fields["data"] = msgspec.json.decode(data)
                    event = decode(fields)
                except msgspec.DecodeError as exc:
                    raise ProtocolError(f"Invalid {name} event") from exc
                if isinstance(event, protocol.ResetEvent):
                    cursor = None
                    rebuilding = False
                elif cursor is None:
                    rebuilding = True
                else:
                    rebuilding = False
                    failures = 0
                yield event
        except HTTP_ERRORS as exc:
            cause = exc
        await stack.aclose()
        current = None
        if failures == 3:
            raise TransportError(
                "Could not resume the event stream"
            ) from cause
        if rebuilding:
            # We have no cursor for a partial snapshot. Start it over.
            yield protocol.ResetEvent(data={})
            rebuilding = False
        await asyncio.sleep(0.25 * 2**failures)
        failures += 1
