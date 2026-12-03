# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import signal
from functools import cached_property
from typing import Any, Literal

import uvicorn

from marimo import _loggers

LOGGER = _loggers.marimo_logger()


def get_websocket_protocol() -> type[asyncio.Protocol] | Literal["auto"]:
    from packaging.version import Version
    from websockets import __version__ as websockets_version

    # Uvicorn 0.50 switched its default to Sans-I/O. Earlier versions
    # use the legacy protocol, which lost its drain lock in websockets 16.
    if Version(uvicorn.__version__) >= Version("0.50.0") or Version(
        websockets_version
    ) < Version("16.0"):
        return "auto"

    from uvicorn.protocols.websockets.websockets_impl import WebSocketProtocol

    class SerializedDrainProtocol(WebSocketProtocol):
        @cached_property
        def _write_lock(self) -> asyncio.Lock:
            return asyncio.Lock()

        async def drain(self) -> None:
            async with self._write_lock:
                await super().drain()

    return SerializedDrainProtocol


def initialize_signals() -> None:
    from packaging import version

    # 0.29.0 changed how uvicorn handles signals
    #
    # https://github.com/encode/uvicorn/pull/1600
    #
    # In 0.29.0, uvicorn re-throws signals after quitting, which leads to
    # ungraceful shutdowns since we use a SIGINT to kill uvicorn in the
    # first place
    #
    # Must be called before a uvicorn server is started
    if version.parse(uvicorn.__version__) >= version.parse("0.29.0"):

        def noop(signum: int, frame: Any) -> None:
            del signum
            del frame

        signal.signal(signal.SIGINT, noop)


def close_uvicorn(server: uvicorn.Server) -> None:
    LOGGER.debug("Shutting down uvicorn")

    # handle_exit records a signal for uvicorn to replay after shutdown.
    # A programmatic shutdown must not synthesize a SIGINT.
    server.should_exit = True

    LOGGER.debug("Shut down uvicorn")
