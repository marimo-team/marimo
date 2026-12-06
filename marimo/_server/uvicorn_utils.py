# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import signal
from typing import TYPE_CHECKING, Any

from marimo import _loggers

if TYPE_CHECKING:
    import uvicorn

LOGGER = _loggers.marimo_logger()


def initialize_signals() -> None:
    # Uvicorn replays SIGINT after shutdown. marimo sends it to stop the
    # server, so install a handler before startup that can absorb the replay.
    def noop(signum: int, frame: Any) -> None:
        del signum, frame

    signal.signal(signal.SIGINT, noop)


def close_uvicorn(server: uvicorn.Server) -> None:
    LOGGER.debug("Shutting down uvicorn")

    # handle_exit records a signal for uvicorn to replay after shutdown.
    # A programmatic shutdown must not synthesize a SIGINT.
    server.should_exit = True

    LOGGER.debug("Shut down uvicorn")
