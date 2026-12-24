# Copyright 2026 Marimo. All rights reserved.
"""Find marimo hosts by reading the records they publish on this machine.

A record can outlive its server, and the operating system can reuse a
process ID. To tell whether the same server is still running, compare
both the process ID and the time the process started.

Clients use only live records. The server can remove stale records.
If we cannot tell which case applies, we leave the file alone and
omit it from discovery.
"""

from __future__ import annotations

import os
import stat
from ipaddress import ip_address
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

import msgspec

from marimo._core import protocol
from marimo._utils.xdg import marimo_state_dir

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


def discover_hosts(
    *, root: Path | None = None
) -> Iterator[protocol.HostRecord]:
    """Yield records for local marimo hosts without contacting them.

    Read `hosts-v1` in marimo's state directory, or pass `root` to read
    another directory. Skip records unless the URL points to a loopback
    address and the process ID and start time match a running process.
    On POSIX, the directory and files must be private to the current user.

    Connect with `HostClient.connect(record.url, token=record.token)`.
    Keep the token secret. A host can exit before your first request.
    """
    directory = root if root is not None else marimo_state_dir() / "hosts-v1"
    for _, record in iter_host_records(directory, state="live"):
        yield record


def _process_state(
    identity: protocol.Process,
) -> Literal["live", "stale", "unknown"]:
    if identity.started_at.tzinfo is None:
        return "unknown"
    try:
        import psutil
    except ImportError:
        return "unknown"

    try:
        process = psutil.Process(identity.pid)
        if process.status() in (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD):
            return "stale"
        start_delta = process.create_time() - identity.started_at.timestamp()
        if abs(start_delta) < 1 and process.is_running():
            return "live"
        # An older process may have recorded the fallback timestamp at startup.
        if start_delta >= 1:
            return "stale"
    except psutil.NoSuchProcess:
        return "stale"
    except (OSError, ValueError, OverflowError, psutil.Error):
        return "unknown"
    return "unknown"


def iter_host_records(
    directory: Path,
    *,
    state: Literal["live", "stale"],
    exclude: Path | None = None,
) -> Iterator[tuple[Path, protocol.HostRecord]]:
    """Yield verified records with their paths so the host can prune stale files."""
    try:
        original = directory.lstat()
        if not stat.S_ISDIR(original.st_mode) or not _private(original):
            return
        paths = sorted(directory.glob("*.json"))
    except OSError:
        return
    for path in paths:
        if path == exclude:
            continue
        try:
            with open(path, "rb", opener=_open_record) as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode) or not _private(info):
                    continue
                raw = file.read(65537)
                if len(raw) > 65536:
                    continue
                record = msgspec.json.decode(raw, type=protocol.HostRecord)
            url = urlsplit(record.url)
            if (
                url.scheme != "http"
                or url.hostname is None
                or not ip_address(url.hostname).is_loopback
                or url.username is not None
                or url.password is not None
                or url.query
                or url.fragment
                or any(c.isspace() or c == "\\" for c in record.url)
                or url.port == 0
            ):
                continue
            if _process_state(record.process) != state:
                continue
            current = directory.lstat()
            if not (_private(current) and os.path.samestat(original, current)):
                return
            entry = path.lstat()
            if os.path.samestat(info, entry) and _private(entry):
                yield path, record
        except (OSError, ValueError, RecursionError, msgspec.DecodeError):
            continue


def _open_record(path: str, flags: int) -> int:
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    return os.open(path, flags)


def _private(info: os.stat_result) -> bool:
    return os.name != "posix" or (
        info.st_uid == os.getuid() and info.st_mode & 0o077 == 0
    )
