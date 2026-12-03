# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio

import pytest
import uvicorn
import websockets
from starlette.applications import Starlette
from uvicorn.server import ServerState

from marimo._server.uvicorn_utils import get_websocket_protocol


@pytest.mark.parametrize(
    ("uvicorn_version", "websockets_version"),
    [("0.23.0", "14.2"), ("0.41.0", "15.0.1"), ("0.50.0", "16.0")],
)
def test_unaffected_versions_use_uvicorn_default(
    monkeypatch: pytest.MonkeyPatch,
    uvicorn_version: str,
    websockets_version: str,
) -> None:
    monkeypatch.setattr(uvicorn, "__version__", uvicorn_version)
    monkeypatch.setattr(websockets, "__version__", websockets_version)
    assert get_websocket_protocol() == "auto"


async def test_keepalive_and_data_can_drain_a_paused_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from uvicorn.protocols.websockets.websockets_impl import WebSocketProtocol

    monkeypatch.setattr(uvicorn, "__version__", "0.41.0")
    monkeypatch.setattr(websockets, "__version__", "16.0")
    protocol = get_websocket_protocol()
    assert protocol != "auto"
    assert issubclass(protocol, WebSocketProtocol)
    connection = protocol(
        uvicorn.Config(Starlette(), ws=protocol), ServerState(), {}
    )
    connection.pause_writing()
    writes = [asyncio.create_task(connection.drain()) for _ in range(2)]
    try:
        await asyncio.sleep(0)
        assert all(not write.done() for write in writes)
    finally:
        connection.resume_writing()
        await asyncio.wait_for(asyncio.gather(*writes), timeout=1)
