# Copyright 2026 Marimo. All rights reserved.
"""Publish a running host's address and credentials for local clients.

The server writes a private file at startup and removes it on shutdown.
If the server exits abruptly, a later server can clean up the file. See
`marimo._utils.host_records` for how readers decide which records still
belong to running servers.
"""

from __future__ import annotations

import atexit
import os
import tempfile
from contextlib import suppress
from datetime import UTC, datetime
from ipaddress import IPv6Address, ip_address
from threading import Thread
from uuid import uuid4

import msgspec

from marimo import _loggers
from marimo._core import protocol
from marimo._server.host import HOST_API_PATH
from marimo._utils.host_records import (
    discover_hosts,
    iter_host_records,
)
from marimo._utils.xdg import marimo_state_dir

__all__ = ["HostRecordFile", "discover_hosts", "host_url"]

LOGGER = _loggers.marimo_logger()


def host_url(host: str, port: int, base_url: str) -> str | None:
    """Build the loopback URL for the host API.

    Returns None when the server binds an address that loopback cannot
    reach, because a record would then name a URL nobody can open.
    """
    name = host.strip("[]")
    if name.lower() == "localhost":
        loopback = "127.0.0.1"
    else:
        try:
            address = ip_address(name)
        except ValueError:
            return None
        if isinstance(address, IPv6Address) and address.ipv4_mapped:
            # Only Python 3.13 treats a mapped loopback as loopback.
            address = address.ipv4_mapped
        if address.is_unspecified:
            # A wildcard IPv6 bind is v6-only, so its loopback is ::1.
            loopback = "[::1]" if address.version == 6 else "127.0.0.1"
        elif address.is_loopback:
            # A socket bound to one loopback address refuses the others.
            loopback = f"[{address}]" if address.version == 6 else str(address)
        else:
            return None
    return f"http://{loopback}:{port}{base_url}{HOST_API_PATH}"


def _process_started_at() -> datetime:
    try:
        import psutil

        started = psutil.Process(os.getpid()).create_time()
        return datetime.fromtimestamp(started, tz=UTC)
    except Exception:
        # The fallback allows discovery but cannot verify process identity.
        return datetime.now(UTC)


class HostRecordFile:
    """A discovery record written at startup and removed at shutdown."""

    def __init__(self, *, url: str, token: str) -> None:
        self._record = protocol.HostRecord(
            version=1,
            process=protocol.Process(
                pid=os.getpid(), started_at=_process_started_at()
            ),
            name="marimo",
            url=url,
            token=token,
        )
        self._path = marimo_state_dir() / "hosts-v1" / f"{uuid4()}.json"
        self._written = False

    def write(self) -> None:
        """Publish the record, then clean up abandoned records in the background."""
        directory = self._path.parent
        directory.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            os.chmod(directory, 0o700)

        data = msgspec.json.format(msgspec.json.encode(self._record))
        fd, tmp_path = tempfile.mkstemp(dir=str(directory), suffix=".tmp")
        try:
            try:
                os.write(fd, data)
            finally:
                os.close(fd)
            if os.name == "posix":
                os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self._path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

        self._written = True
        atexit.register(self.remove)
        LOGGER.debug("Wrote host record %s", self._path)
        with suppress(RuntimeError):
            Thread(target=self._prune_stale, daemon=True).start()

    def _prune_stale(self) -> None:
        # An open record can block its removal on Windows.
        for path, _ in iter_host_records(
            self._path.parent, state="stale", exclude=self._path
        ):
            with suppress(OSError):
                path.unlink()

    def remove(self) -> None:
        """Remove the record. Safe to call more than once."""
        if not self._written or os.getpid() != self._record.process.pid:
            return
        self._written = False
        try:
            self._path.unlink(missing_ok=True)
            LOGGER.debug("Removed host record %s", self._path)
        except OSError as e:
            LOGGER.warning(
                "Could not remove host record %s: %s", self._path, e
            )
