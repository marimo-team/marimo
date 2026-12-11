# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import http.client
import io
import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import Mock

import msgspec
import pytest
from click.testing import CliRunner

from marimo._cli.cli import main as cli_main
from marimo._cli.pair import commands, forwarder
from marimo._cli.pair.artifacts import AgentMessageFiles
from marimo._cli.pair.client import (
    PairConnectionError,
    PairError,
    SSEEvent,
    StaleNotebookError,
)
from marimo._cli.pair.connection import ConnectionStore, connection_identity
from marimo._cli.pair.delivery import DeliveryTarget, ProcessHandle
from marimo._cli.pair.forwarder import ForwarderConfig, run_forwarder
from marimo._cli.pair.target import ExecutionTarget
from tests._cli.test_pair_delivery import record

if TYPE_CHECKING:
    import queue


class RecordingInbox:
    inbox_bytes = 512

    def __init__(self) -> None:
        self.messages: list[str] = []
        self.living = True

    def alive(self) -> bool:
        return self.living

    def send(self, text: str) -> None:
        self.messages.append(text)


@pytest.fixture
def config() -> ForwarderConfig:
    return ForwarderConfig(
        "http://server",
        "s_one",
        "identity",
        "private-token",
        DeliveryTarget(
            "codex",
            "thread",
            "Codex",
            process=ProcessHandle.capture(os.getpid()),
        ),
    )


def install_stream(
    monkeypatch: pytest.MonkeyPatch,
    scripts: list[list[SSEEvent | Exception | None]],
) -> Mock:
    calls = Mock()

    def read(
        config: ForwarderConfig,
        incoming: queue.Queue[SSEEvent | Exception | None],
        stopped: threading.Event,
        _responses: object,
        _cursor: str | None = None,
    ) -> None:
        calls(config)
        for event in scripts.pop(0):
            if event is None:
                event = SSEEvent(
                    "attachment.removed",
                    json.dumps({"id": "att-one"}),
                )
            if stopped.is_set():
                return
            incoming.put(event)
            if isinstance(event, SSEEvent) and event.name == "attachment":
                incoming.put(SSEEvent("ready", "{}"))

    monkeypatch.setattr(forwarder, "_read_stream", read)
    return calls


def attached(identity: str = "identity") -> SSEEvent:
    return SSEEvent(
        "attachment",
        json.dumps({"attachment": {"identity": identity, "id": "att-one"}}),
    )


def custom_event(
    event_type: str, value: object, cursor: str | None = None
) -> SSEEvent:
    return SSEEvent(
        "custom",
        json.dumps(
            {
                "custom": {"type": event_type, "data": value},
                "time": "2026-10-13T20:00:00Z",
            }
        ),
        cursor,
    )


def agent_message(value: object) -> SSEEvent:
    return custom_event(
        "marimo.agents.message.v1", {"message": value, "to": None}
    )


def test_coalescing_bounds_final_messages(
    config: ForwarderConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(AgentMessageFiles, "cleanup", lambda _: None)
    install_stream(
        monkeypatch,
        [
            [
                attached(),
                agent_message("one"),
                agent_message("two"),
                agent_message("😀" * 1000),
                agent_message({"lens": "custom"}),
                None,
            ]
        ],
    )
    inbox = RecordingInbox()
    ready = Mock()
    run_forwarder(config, inbox, ready=ready)
    ready.assert_called_once()
    assert len(inbox.messages) == 3
    assert "one" in inbox.messages[0]
    assert "two" in inbox.messages[0]
    for message in inbox.messages:
        assert len(message.encode("utf-8")) <= inbox.inbox_bytes
    path = Path(
        inbox.messages[1].rsplit("Complete JSON agent message: ", 1)[1][:-1]
    )
    assert json.loads(path.read_text(encoding="utf-8")) == "😀" * 1000


def test_reconnect_preserves_identity(
    config: ForwarderConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = install_stream(
        monkeypatch,
        [
            [
                attached(),
                agent_message("first"),
                http.client.IncompleteRead(b""),
            ],
            [attached(), SSEEvent("heartbeat", ""), agent_message(None), None],
        ],
    )
    inbox = RecordingInbox()
    ready = Mock()
    run_forwarder(config, inbox, ready=ready)
    assert calls.call_args_list == [((config,),), ((config,),)]
    ready.assert_called_once()
    assert len(inbox.messages) == 2
    assert inbox.messages[0].endswith("first")
    assert inbox.messages[1].endswith("null")


def test_reconnect_backoff_caps_and_resets_after_attachment(
    config: ForwarderConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    dropped = PairConnectionError("wording can change")
    scripts: list[list[SSEEvent | Exception | None]] = [[attached(), dropped]]
    scripts.extend([[dropped] for _ in range(8)])
    scripts.extend([[attached(), dropped], [attached(), None]])
    install_stream(monkeypatch, scripts)
    wait = Mock(return_value=True)
    monkeypatch.setattr(forwarder, "_wait_reconnect", wait)
    ready = Mock()
    run_forwarder(config, RecordingInbox(), ready=ready)
    assert [call.args[1] for call in wait.call_args_list] == [
        0.1,
        0.2,
        0.4,
        0.8,
        1.6,
        3.2,
        5.0,
        5.0,
        5.0,
        0.1,
    ]
    ready.assert_called_once()


def test_authentication_failure_after_attachment_does_not_reconnect(
    config: ForwarderConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = install_stream(
        monkeypatch, [[attached(), PairError("Authentication failed.")]]
    )
    with pytest.raises(PairError, match="could not continue"):
        run_forwarder(config, RecordingInbox(), ready=Mock())
    calls.assert_called_once()


def test_reconnect_wait_stops_when_harness_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inbox = RecordingInbox()
    monkeypatch.setattr(
        forwarder,
        "time",
        SimpleNamespace(
            monotonic=time.monotonic,
            sleep=lambda _: setattr(inbox, "living", False),
        ),
    )
    assert not forwarder._wait_reconnect(inbox, 5)


@pytest.mark.parametrize(
    ("first", "reason"),
    [
        (
            agent_message("too early"),
            "The notebook stream did not confirm its attachment.",
        ),
        (
            attached("wrong"),
            "The notebook stream did not confirm its attachment.",
        ),
        (PairError("Authentication failed."), "Authentication failed."),
        (
            OSError("http://server/?access_token=private-token"),
            "The agent message stream could not continue.",
        ),
    ],
)
def test_startup_failure(
    config: ForwarderConfig,
    monkeypatch: pytest.MonkeyPatch,
    first: SSEEvent | Exception,
    reason: str,
) -> None:
    install_stream(monkeypatch, [[first]])
    ready = Mock()
    with pytest.raises(PairError) as error:
        run_forwarder(config, RecordingInbox(), ready=ready)
    assert str(error.value) == reason
    ready.assert_not_called()


def test_stale_notebook_exit(
    config: ForwarderConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_stream(
        monkeypatch,
        [
            [attached(), OSError("drop")],
            [StaleNotebookError("Invalid stable session id")],
        ],
    )
    run_forwarder(config, RecordingInbox(), ready=Mock())


def test_send_failure_does_not_retry_delivery(
    config: ForwarderConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_stream(monkeypatch, [[attached(), agent_message("once"), None]])
    inbox = RecordingInbox()
    send = Mock(side_effect=PairError("rejected"))
    monkeypatch.setattr(inbox, "send", send)
    with pytest.raises(PairError, match="rejected"):
        run_forwarder(config, inbox, ready=Mock())
    send.assert_called_once()


def test_dead_harness_closes_reader(
    config: ForwarderConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    inbox = RecordingInbox()
    closed = threading.Event()

    def read(
        _config: object,
        incoming: queue.Queue[SSEEvent | Exception | None],
        stopped: threading.Event,
        _responses: object,
        _cursor: str | None = None,
    ) -> None:
        incoming.put(attached())
        incoming.put(SSEEvent("ready", "{}"))
        stopped.wait(timeout=2)
        closed.set()

    monkeypatch.setattr(forwarder, "_read_stream", read)
    monkeypatch.setattr(forwarder, "_LIVENESS_SECONDS", 0.01)
    run_forwarder(config, inbox, ready=lambda: setattr(inbox, "living", False))
    assert closed.is_set()


def test_dead_harness_never_connects(
    config: ForwarderConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = install_stream(monkeypatch, [])
    inbox = RecordingInbox()
    inbox.living = False
    run_forwarder(config, inbox, ready=Mock())
    calls.assert_not_called()


def test_detached_platform_options(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(subprocess, "DETACHED_PROCESS", 8, raising=False)
    monkeypatch.setattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 512, raising=False
    )
    assert forwarder.detached_options() == {"creationflags": 520}
    monkeypatch.setattr(sys, "platform", "darwin")
    assert forwarder.detached_options() == {"start_new_session": True}


@pytest.mark.parametrize("ready_line", [b"attached\n", b"attached\r\n"])
def test_start_forwarder_accepts_platform_newlines(
    ready_line: bytes,
    config: ForwarderConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = replace(
        config,
        identity=connection_identity(
            config.notebook, config.target.kind, config.target.address
        ),
    )
    process = Mock(
        pid=os.getpid(),
        stdin=io.BytesIO(),
        stdout=io.BytesIO(ready_line),
    )
    process.poll.return_value = None
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=process))
    stop = Mock()
    monkeypatch.setattr(ProcessHandle, "stop", stop)
    store = ConnectionStore(tmp_path)

    connection = forwarder.start_forwarder(config, store)

    assert store.load(config.identity) == connection
    stop.assert_not_called()


def test_start_forwarder_reports_the_child_reason(
    config: ForwarderConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = replace(
        config,
        identity=connection_identity(
            config.notebook, config.target.kind, config.target.address
        ),
    )
    process = Mock(
        pid=os.getpid(),
        stdin=io.BytesIO(),
        stdout=io.BytesIO(
            b"failed: The notebook stream did not confirm its attachment.\r\n"
        ),
    )
    process.poll.return_value = None
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=process))
    stop = Mock()
    monkeypatch.setattr(ProcessHandle, "stop", stop)
    store = ConnectionStore(tmp_path / "connections-v1")

    with pytest.raises(PairError) as error:
        forwarder.start_forwarder(config, store)

    log = tmp_path / f"forwarder-{config.identity}.log"
    assert str(error.value) == (
        f"The notebook stream did not confirm its attachment. Details: {log}"
    )
    assert store.load(config.identity) is None
    stop.assert_called_once()


def run_main(
    config: ForwarderConfig,
    store: ConnectionStore,
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    bootstrap = msgspec.json.encode(
        forwarder._Bootstrap(config, str(store.root))
    ).decode()
    stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(bootstrap))
    monkeypatch.setattr(sys, "stdout", stdout)
    handlers = list(forwarder._LOGGER.handlers)
    level = forwarder._LOGGER.level
    try:
        forwarder.main()
    finally:
        for handler in forwarder._LOGGER.handlers:
            if handler not in handlers:
                forwarder._LOGGER.removeHandler(handler)
                handler.close()
        forwarder._LOGGER.setLevel(level)
    return stdout.getvalue()


def test_failed_ownership_check_is_logged(
    config: ForwarderConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = replace(
        config,
        identity=connection_identity(
            config.notebook, config.target.kind, config.target.address
        ),
    )
    store = ConnectionStore(tmp_path / "connections-v1")
    store.root.mkdir()

    output = run_main(config, store, monkeypatch)

    reason = "The agent message forwarder does not own its connection."
    assert output == f"failed: {reason}\n"
    log = tmp_path / f"forwarder-{config.identity}.log"
    assert log.read_text(encoding="utf-8") == f"{reason}\n"


def test_unexpected_failure_logs_only_its_type(
    config: ForwarderConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = ProcessHandle.capture(os.getpid())
    connection = record(owner, conversation="thread")
    config = replace(config, identity=connection.identity)
    store = ConnectionStore(tmp_path / "connections-v1")
    store.save(connection)
    harness = Mock()
    harness.open_inbox.side_effect = RuntimeError(
        "http://server/?access_token=private-token"
    )
    monkeypatch.setattr(forwarder, "harness_for", lambda _kind: harness)

    output = run_main(config, store, monkeypatch)

    reason = (
        "The agent message forwarder stopped after a malformed stream "
        "or I/O error."
    )
    assert output == f"failed: {reason}\n"
    log = tmp_path / f"forwarder-{config.identity}.log"
    assert log.read_text(encoding="utf-8") == f"{reason} (RuntimeError)\n"
    assert store.load(config.identity) is None


@pytest.fixture
def isolated_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> ConnectionStore:
    monkeypatch.setenv("CODEX_SESSION_ID", "thread")
    monkeypatch.setattr(
        commands,
        "resolve_target",
        lambda **_: ExecutionTarget(
            "http://server", "s_one", "host-token", "s_one"
        ),
    )
    store = ConnectionStore(tmp_path)
    monkeypatch.setattr(commands, "ConnectionStore", lambda: store)
    return store


def test_connect_and_detach_lifecycle(
    isolated_cli: ConnectionStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = ProcessHandle.capture(os.getpid())
    target = DeliveryTarget("codex", "thread", "Codex", process=owner)
    harness = Mock()
    harness.detect.return_value = target
    check = Mock()
    monkeypatch.setattr(harness, "check", check)
    monkeypatch.setattr(
        forwarder, "detect_target", lambda *_args, **_kwargs: (harness, target)
    )
    start = Mock(return_value=record(owner))
    stop = Mock()
    monkeypatch.setattr(forwarder, "start_forwarder", start)
    monkeypatch.setattr(ProcessHandle, "stop", stop)
    previous = record(owner)
    isolated_cli.save(previous)
    runner = CliRunner()
    result = runner.invoke(
        cli_main,
        [
            "pair",
            *["connect", "--url", "http://server", "--notebook", "s_one"],
        ],
    )
    assert result.exit_code == 0, result.output
    check.assert_not_called()
    stop.assert_called_once()
    assert start.call_args.args[0].identity == previous.identity
    assert isolated_cli.load(previous.identity) is None
    isolated_cli.save(previous)
    result = runner.invoke(
        cli_main,
        ["pair", *["detach", "--notebook", "s_one"]],
    )
    assert result.exit_code == 0, result.output
    assert isolated_cli.load(previous.identity) is None
    assert stop.call_count == 2


def test_stream_close_interrupts_blocked_read() -> None:
    import socket

    from marimo._cli.pair.client import EventStream

    left, right = socket.socketpair()
    finished = threading.Event()

    def read() -> None:
        try:
            assert left.recv(1) == b""
        finally:
            finished.set()

    thread = threading.Thread(target=read)
    try:
        thread.start()
        response = Mock()
        EventStream(response, left).close()
        assert finished.wait(timeout=1)
        response.close.assert_called_once()
        assert left.fileno() == -1
    finally:
        left.close()
        right.close()
        thread.join(timeout=1)


def test_heartbeat_parser_is_opt_in() -> None:
    from marimo._cli.pair.client import iter_sse

    lines = [
        b": keep-alive\n",
        b"\n",
        b"event: custom\n",
        b"data: null\n",
        b"\n",
    ]
    assert list(iter_sse(lines)) == [SSEEvent("custom", "null")]
    assert list(iter_sse(lines, heartbeats=True)) == [
        SSEEvent("heartbeat", ""),
        SSEEvent("custom", "null"),
    ]


def test_reconnect_uses_processed_cursor_and_ignores_old_removal(
    config: ForwarderConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    cursors: list[str | None] = []

    def message_event(data: dict[str, object], cursor: str) -> SSEEvent:
        return custom_event("marimo.agents.message.v1", data, cursor)

    scripts: list[list[SSEEvent | Exception | None]] = [
        [
            attached(),
            SSEEvent("ready", "{}", "10"),
            message_event({"message": "first", "to": None}, "11"),
            message_event({"message": "other agent", "to": "other"}, "12"),
            message_event({"message": "missing recipient"}, "13"),
            message_event({"message": "invalid recipient", "to": 1}, "14"),
            message_event({"to": None}, "15"),
            OSError("drop"),
        ],
        [
            SSEEvent(
                "attachment.removed",
                json.dumps({"id": "att-one"}),
                "16",
            ),
            custom_event("other", "ignore", "17"),
            message_event(
                {"message": "replayed", "to": config.identity}, "18"
            ),
            message_event({"message": "broadcast", "to": None}, "19"),
            message_event({"message": "other replay", "to": "other"}, "20"),
            SSEEvent(
                "attachment",
                json.dumps(
                    {
                        "attachment": {
                            "identity": config.identity,
                            "id": "att-two",
                        }
                    }
                ),
                "21",
            ),
            SSEEvent("ready", "{}", "21"),
            SSEEvent(
                "attachment.removed",
                json.dumps({"id": "att-two"}),
                "22",
            ),
        ],
    ]

    def read(
        _config: ForwarderConfig,
        incoming: queue.Queue[SSEEvent | Exception | None],
        _stopped: threading.Event,
        _responses: object,
        cursor: str | None = None,
    ) -> None:
        cursors.append(cursor)
        for event in scripts.pop(0):
            incoming.put(event)

    monkeypatch.setattr(forwarder, "_read_stream", read)
    inbox = RecordingInbox()
    ready = Mock()
    run_forwarder(config, inbox, ready=ready)
    assert cursors == [None, "15"]
    assert [message.splitlines()[1::3] for message in inbox.messages] == [
        ["first"],
        ["replayed", "broadcast"],
    ]
    ready.assert_called_once()


def test_reset_replaces_attachment_without_second_ready(
    config: ForwarderConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_stream(
        monkeypatch,
        [
            [
                attached(),
                SSEEvent("reset", "{}"),
                attached(),
                agent_message({"opaque": [1, None]}),
                None,
            ]
        ],
    )
    inbox = RecordingInbox()
    ready = Mock()
    run_forwarder(config, inbox, ready=ready)
    ready.assert_called_once()
    assert inbox.messages[0].endswith('{"opaque": [1, null]}')


@pytest.mark.parametrize(
    "selector",
    [
        ["--session", "nb-one"],
        ["--notebook", "nb-one"],
        ["--url", "http://server/base"],
        ["--url", "http://server/base", "--session", "sess-one"],
    ],
)
@pytest.mark.parametrize(
    "credential", ["discovery", "token", "file", "environment"]
)
@pytest.mark.usefixtures("isolated_cli")
def test_connect_target_options(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    selector: list[str],
    credential: str,
) -> None:
    owner = ProcessHandle.capture(os.getpid())
    delivery = DeliveryTarget("codex", "thread", "Codex", process=owner)
    adapter = Mock()
    adapter.detect.return_value = delivery
    monkeypatch.setattr(
        forwarder,
        "detect_target",
        lambda *_args, **_kwargs: (adapter, delivery),
    )
    options: list[str] = []
    expected_token = None
    monkeypatch.delenv("MARIMO_TOKEN", raising=False)
    if credential == "token":
        options = ["--token", "explicit"]
        expected_token = "explicit"
        monkeypatch.setenv("MARIMO_TOKEN", "environment")
    elif credential == "file":
        path = tmp_path / "token"
        path.write_text("from-file")
        options = ["--token-file", str(path)]
        expected_token = "from-file"
    elif credential == "environment":
        monkeypatch.setenv("MARIMO_TOKEN", "environment")
        expected_token = "environment"
    resolve = Mock(
        return_value=ExecutionTarget(
            "http://server/base",
            "sess-one",
            expected_token or "private",
            "nb-one",
        )
    )
    start = Mock()
    monkeypatch.setattr(commands, "resolve_target", resolve)
    monkeypatch.setattr(forwarder, "start_forwarder", start)
    result = CliRunner().invoke(
        cli_main, ["pair", "connect", *selector, *options]
    )
    assert result.exit_code == 0, result.output
    assert resolve.call_args.kwargs["require_notebook"] is True
    assert resolve.call_args.kwargs["token"] == expected_token
    flags = dict(zip(selector[::2], selector[1::2], strict=True))
    assert resolve.call_args.kwargs["url"] == flags.get("--url")
    assert resolve.call_args.kwargs["session_id"] == flags.get("--session")
    assert resolve.call_args.kwargs["notebook_id"] == flags.get("--notebook")
    config = start.call_args.args[0]
    assert config.notebook == "nb-one"
    assert config.url == "http://server/base/api/marimo/v1"
    assert config.token == (expected_token or "private")
    assert config.token not in result.output


@pytest.mark.parametrize(
    ("options", "error"),
    [
        ([], "Pass --notebook"),
        (["--session", ""], "must not be empty"),
        (["--session", "one", "--notebook", "two"], "not both"),
        (["--session", "one", "--token", ""], "token must not be empty"),
        (
            [
                "--session",
                "one",
                "--token",
                "secret",
                "--token-file",
                "unused",
            ],
            "not both",
        ),
    ],
)
def test_connect_rejects_invalid_options_before_starting(
    monkeypatch: pytest.MonkeyPatch,
    options: list[str],
    error: str,
) -> None:
    start = Mock()
    monkeypatch.setattr(forwarder, "start_forwarder", start)
    result = CliRunner().invoke(cli_main, ["pair", "connect", *options])
    assert result.exit_code != 0
    assert error.lower() in result.output.lower()
    start.assert_not_called()
