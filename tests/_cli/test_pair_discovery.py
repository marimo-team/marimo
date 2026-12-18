# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import io
import threading
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import msgspec
import pytest
from inline_snapshot import snapshot

from marimo._cli.pair import discovery
from marimo._cli.pair.client import HostEndpoint
from marimo._core import protocol
from tests._core.conftest import project, record


def catalog(*, ready: bool = True) -> bytes:
    entries: list[tuple[str, object]] = [
        (
            "project",
            protocol.ProjectMessage(
                msgspec.structs.replace(project(), root="/work")
            ),
        ),
    ]
    ended = protocol.RuntimeEnded(
        ended_at=datetime(2026, 1, 2, tzinfo=UTC),
        outcome=protocol.RuntimeFailedOutcome(message=None),
    )
    for name, state in [
        ("live", protocol.RuntimeReady()),
        ("closed", None),
        ("dead", ended),
        ("untitled", protocol.RuntimeReady()),
    ]:
        notebook = msgspec.structs.replace(
            record(name),
            path=None if name == "untitled" else "analysis.py",
            name=name,
        )
        entries.append(("notebook", protocol.NotebookMessage(notebook)))
        if state is not None:
            runtime = protocol.Runtime(
                id=protocol.RuntimeId(f"rt-{name}"),
                notebook_id=notebook.id,
                marimo_version=None,
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
                state=state,
            )
            entries.append(("runtime", protocol.RuntimeMessage(runtime)))
    if ready:
        entries.append(("ready", {}))
    return b"".join(
        b"event: "
        + name.encode()
        + b"\ndata: "
        + msgspec.json.encode(value)
        + b"\n\n"
        for name, value in entries
    )


def test_listing_keeps_only_running_notebooks_and_closes_the_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    response = MagicMock()
    response.__iter__.side_effect = lambda: iter(
        catalog().splitlines(keepends=True)
    )
    monkeypatch.setattr(discovery, "open_response", lambda **_: response)
    result = discovery.list_running_notebooks(
        [HostEndpoint("http://127.0.0.1:2718/base/api/marimo/v1", "secret")]
    )
    assert msgspec.to_builtins(result) == snapshot(
        {
            "notebooks": [
                {
                    "id": "live",
                    "name": "live",
                    "path": str(Path("/work/analysis.py")),
                    "url": "http://127.0.0.1:2718/base",
                    "status": "running",
                },
                {
                    "id": "untitled",
                    "name": "untitled",
                    "path": None,
                    "url": "http://127.0.0.1:2718/base",
                    "status": "running",
                },
            ],
            "warnings": [],
        }
    )
    response.close.assert_called_once()


def test_concurrent_hosts_use_prebuilt_decoders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = catalog()
    ready = threading.Barrier(2)

    def open_response(**_: object) -> io.BytesIO:
        ready.wait(timeout=5)
        return io.BytesIO(data)

    # Catch lazy type resolution even if another test warmed msgspec's cache.
    def unexpected_decode(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Discovery workers must use prebuilt decoders")

    monkeypatch.setattr(discovery, "open_response", open_response)
    monkeypatch.setattr(msgspec.json, "decode", unexpected_decode)
    monkeypatch.setattr(msgspec.json, "Decoder", unexpected_decode)
    hosts = [
        HostEndpoint(f"http://127.0.0.1:{port}", "secret")
        for port in (2718, 2719)
    ]
    result = discovery.list_running_notebooks(hosts)
    assert result.warnings == []
    assert [(n.id, n.url) for n in result.notebooks] == [
        (name, host.url) for name in ("live", "untitled") for host in hosts
    ]


@pytest.mark.parametrize("failure", ["incomplete", "malformed", "timeout"])
def test_listing_preserves_other_servers_when_a_snapshot_fails(
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    def open_response(*, url: str, **_: object) -> MagicMock:
        response = MagicMock()
        data = catalog()
        if ":2719/" in url:
            if failure == "timeout":
                raise TimeoutError("secret diagnostic")
            data = (
                catalog(ready=False)
                if failure == "incomplete"
                else b'event: notebook\ndata: {"secret":}\n\n'
            )
        response.__iter__.return_value = iter(data.splitlines(keepends=True))
        return response

    monkeypatch.setattr(discovery, "open_response", open_response)
    result = discovery.list_running_notebooks(
        [
            HostEndpoint(f"http://127.0.0.1:{port}/api/marimo/v1", "secret")
            for port in [2718, 2719]
        ]
    )
    assert [n.id for n in result.notebooks] == ["live", "untitled"]
    assert result.warnings == [
        "Could not list notebooks on http://127.0.0.1:2719/api/marimo/v1."
    ]


def test_snapshot_deadline_includes_heartbeat_traffic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticks = iter([0.0, 1.0, 10.0])
    monkeypatch.setattr(discovery, "monotonic", lambda: next(ticks))
    lines = discovery._bounded_lines([b": ping\n", b": ping\n"])
    assert next(lines) == b": ping\n"
    with pytest.raises(TimeoutError):
        next(lines)
