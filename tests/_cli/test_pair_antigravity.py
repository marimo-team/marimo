# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import replace
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest
from click.testing import CliRunner

from marimo._cli.cli import main
from marimo._cli.pair.client import PairError, PairInputError
from marimo._cli.pair.connection import ConnectionStore
from marimo._cli.pair.delivery import DeliveryTarget, ProcessHandle
from marimo._cli.pair.harnesses import detect_target, environment_identity
from marimo._cli.pair.harnesses.antigravity import AntigravityHarness
from tests._cli._pair_server import pair_test_server

if TYPE_CHECKING:
    from pathlib import Path

_TARGET = DeliveryTarget("antigravity", "conversation-one", "Antigravity")


def test_identity() -> None:
    harness = AntigravityHarness()
    assert harness.kind == "antigravity"
    assert (
        harness.identity(
            {
                "ANTIGRAVITY_AGENT": "1",
                "ANTIGRAVITY_CONVERSATION_ID": "conversation-one",
                "ANTIGRAVITY_LS_ADDRESS": "12345",
                "ANTIGRAVITY_CSRF_TOKEN": "private-token",
                "ANTIGRAVITY_AGENTAPI_EXE": "/path/to/agy",
            }
        )
        == "conversation-one"
    )
    assert harness.identity({}) is None
    with pytest.raises(
        PairInputError, match="did not export a conversation ID"
    ):
        harness.identity({"ANTIGRAVITY_AGENT": "1"})


@pytest.fixture
def session_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    if sys.platform == "win32":
        pytest.skip("The fake agy executable uses a POSIX shell")
    executable = tmp_path / "agy"
    executable.write_text(
        "#!/bin/sh\n"
        '[ "$1" = agentapi ] &&\n'
        '[ "$3" = conversation-one ] &&\n'
        '[ "$ANTIGRAVITY_LS_ADDRESS" = 12345 ] &&\n'
        '[ "$ANTIGRAVITY_CSRF_TOKEN" = private-token ] || exit 1\n'
        'case "$2" in\n'
        '  get-conversation-metadata) [ "$#" -eq 3 ] ;;\n'
        '  send-message) [ "$#" -eq 4 ] && printf "%s\\0" "$@" > "$0.args" ;;\n'
        "  *) exit 1 ;;\n"
        "esac\n"
    )
    executable.chmod(0o700)
    env = {
        "ANTIGRAVITY_AGENT": "1",
        "ANTIGRAVITY_CONVERSATION_ID": "conversation-one",
        "ANTIGRAVITY_LS_ADDRESS": "12345",
        "ANTIGRAVITY_CSRF_TOKEN": "private-token",
        "ANTIGRAVITY_AGENTAPI_EXE": str(executable),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return env


@pytest.fixture
def agy_owner(
    session_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> ProcessHandle:
    import psutil

    process = psutil.Process()
    ancestor = Mock(spec=psutil.Process, pid=process.pid)
    ancestor.exe.return_value = session_env["ANTIGRAVITY_AGENTAPI_EXE"]
    monkeypatch.setattr(psutil.Process, "parents", lambda _self: [ancestor])
    return ProcessHandle.capture(process.pid)


def test_detect_ready_session(
    session_env: dict[str, str], agy_owner: ProcessHandle
) -> None:
    assert AntigravityHarness().detect(session_env) == replace(
        _TARGET, process=agy_owner
    )


@pytest.mark.parametrize(
    "key", ["ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN"]
)
def test_missing_session_variable(
    session_env: dict[str, str], agy_owner: ProcessHandle, key: str
) -> None:
    del session_env[key]
    harness = AntigravityHarness()
    with pytest.raises(PairInputError, match=key):
        harness.detect(session_env)
    assert harness.detect(session_env, check_ready=False) == replace(
        _TARGET, process=agy_owner
    )


@pytest.mark.usefixtures("agy_owner")
def test_missing_executable(session_env: dict[str, str]) -> None:
    del session_env["ANTIGRAVITY_AGENTAPI_EXE"]
    harness = AntigravityHarness()
    for check_ready in (True, False):
        with pytest.raises(PairInputError, match="ANTIGRAVITY_AGENTAPI_EXE"):
            harness.detect(session_env, check_ready=check_ready)


def test_owner_is_the_agentapi_executable(
    session_env: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import psutil

    other = tmp_path / "other"
    other.touch()
    shell = Mock(spec=psutil.Process, pid=1)
    shell.exe.return_value = str(other)
    unreadable = Mock(spec=psutil.Process, pid=1)
    unreadable.exe.side_effect = psutil.AccessDenied()
    server = Mock(spec=psutil.Process, pid=os.getpid())
    server.exe.return_value = session_env["ANTIGRAVITY_AGENTAPI_EXE"]
    monkeypatch.setattr(
        psutil.Process, "parents", lambda _self: [shell, unreadable, server]
    )
    target = AntigravityHarness().detect(session_env)
    assert target is not None
    assert target.process == ProcessHandle.capture(os.getpid())

    monkeypatch.setattr(
        psutil.Process, "parents", lambda _self: [shell, unreadable]
    )
    with pytest.raises(PairInputError, match="native Antigravity session"):
        AntigravityHarness().detect(session_env)


def test_reject_unknown_conversation(
    session_env: dict[str, str], agy_owner: ProcessHandle
) -> None:
    session_env["ANTIGRAVITY_CONVERSATION_ID"] = "unknown-conversation"
    with pytest.raises(PairInputError, match="Could not verify"):
        AntigravityHarness().detect(session_env, process=agy_owner)


@pytest.mark.usefixtures("session_env")
def test_check_current_session() -> None:
    AntigravityHarness().check()


def test_detect_explicit_owner(
    session_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import psutil

    monkeypatch.setattr(psutil.Process, "parents", lambda _self: [])
    harness = AntigravityHarness()
    with pytest.raises(PairInputError, match="native Antigravity session"):
        harness.detect(session_env)
    owner = ProcessHandle.capture(os.getpid())
    assert harness.detect(session_env, process=owner) == replace(
        _TARGET, process=owner
    )


@pytest.mark.usefixtures("session_env")
def test_send(tmp_path: Path) -> None:
    inbox = AntigravityHarness().open_inbox(_TARGET)
    message = "Notebook payload 🐍\nSecond line"
    inbox.send(message)
    assert (tmp_path / "agy.args").read_bytes().split(b"\0") == [
        b"agentapi",
        b"send-message",
        b"conversation-one",
        message.encode(),
        b"",
    ]
    assert inbox.inbox_bytes == 8192


@pytest.mark.usefixtures("session_env")
def test_send_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "wrong-token")
    with pytest.raises(PairError, match="Antigravity rejected the message"):
        AntigravityHarness().open_inbox(_TARGET).send("Notebook payload")


def test_send_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTIGRAVITY_AGENTAPI_EXE", "/fake/agy")
    run = Mock(side_effect=subprocess.TimeoutExpired("/fake/agy", 15))
    monkeypatch.setattr(subprocess, "run", run)
    inbox = AntigravityHarness().open_inbox(_TARGET)
    with pytest.raises(PairError, match="Could not deliver"):
        inbox.send("Notebook payload")
    assert run.call_args.kwargs["timeout"] == 15


def test_inbox_lifetime() -> None:
    owner = ProcessHandle.capture(os.getpid())
    harness = AntigravityHarness()
    for process, alive in [
        (owner, True),
        (ProcessHandle(owner.pid, 0), False),
        (None, False),
    ]:
        target = replace(_TARGET, process=process)
        assert harness.open_inbox(target).alive() is alive


def test_discover_antigravity(
    session_env: dict[str, str], agy_owner: ProcessHandle
) -> None:
    harness, target = detect_target(session_env, None)
    assert isinstance(harness, AntigravityHarness)
    assert target == replace(_TARGET, process=agy_owner)
    assert environment_identity(session_env) == (
        "antigravity",
        "conversation-one",
    )


def test_nested_harnesses(
    session_env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import psutil

    codex = Mock(spec=psutil.Process, pid=os.getpid())
    codex.name.return_value = "codex"
    agy = Mock(spec=psutil.Process, pid=os.getpid())
    agy.name.return_value = "agy"
    agy.exe.return_value = session_env["ANTIGRAVITY_AGENTAPI_EXE"]
    monkeypatch.setattr(psutil.Process, "parents", lambda _self: [agy, codex])
    session_env["CODEX_THREAD_ID"] = "codex-thread"
    with pytest.raises(PairInputError, match="Nested harnesses detected"):
        detect_target(session_env, None, check_ready=False)
    with pytest.raises(PairInputError, match="Nested harnesses detected"):
        environment_identity(session_env)


@pytest.mark.usefixtures("agy_owner")
def test_connect_and_detach_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    session_env: dict[str, str],
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    runner = CliRunner()
    with pair_test_server(tmp_path) as notebook:
        options = [
            "--harness",
            "antigravity",
            "--notebook",
            notebook.notebook_id,
        ]
        try:
            connected = runner.invoke(
                main, ["pair", "connect", "--url", notebook.url, *options]
            )
            assert connected.exit_code == 0, connected.output
            assert "Connected as antigravity." in connected.output
            detached = runner.invoke(main, ["pair", "detach", *options])
            assert detached.exit_code == 0, detached.output
            assert detached.output == "Detached.\n"
        finally:
            store = ConnectionStore()
            record = store.select(
                notebook.notebook_id,
                kind="antigravity",
                conversation=session_env["ANTIGRAVITY_CONVERSATION_ID"],
            )
            if record is not None:
                store.stop(record.identity)
