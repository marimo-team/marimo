# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import io
import json
import os
import queue
import subprocess
import sys
import threading
import time
import urllib.request
from contextlib import ExitStack, closing
from pathlib import Path
from typing import TYPE_CHECKING

import msgspec
import pytest
from click.testing import CliRunner

from marimo._cli.cli import main as cli_main
from marimo._cli.pair import commands
from marimo._cli.pair.client import (
    execute,
    iter_sse,
    open_events,
    resolve_host,
)
from marimo._cli.pair.connection import ConnectionStore, connection_identity
from marimo._cli.pair.delivery import DeliveryTarget, ProcessHandle
from marimo._cli.pair.forwarder import ForwarderConfig
from marimo._cli.pair.harnesses.codex import CodexHarness
from tests._cli._pair_server import pair_test_server

if TYPE_CHECKING:
    from collections.abc import Mapping


def wait_messages(path: Path, count: int) -> list[dict[str, str]]:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            messages = [
                json.loads(line) for line in path.read_text().splitlines()
            ]
            if len(messages) >= count:
                return messages
        except (FileNotFoundError, ValueError):
            pass
        time.sleep(0.05)
    raise AssertionError(
        "The detached forwarder did not deliver the expected messages."
    )


def test_cell_publishes_without_agents(tmp_path: Path) -> None:
    with pair_test_server(
        tmp_path,
        token="editor-test-secret",
        base_url="/prefix",
        skew_protection=True,
    ) as server:
        host = resolve_host(server.url)
        with closing(
            open_events(
                url=host.url,
                notebook=server.notebook_id,
                token=host.token,
                identity="observer",
                name="Observer",
                kind="human",
                read_timeout=5,
            )
        ) as response:
            events = iter_sse(response)
            assert any(event.name == "ready" for event in events)
            result = execute(
                url=server.url,
                session_id=server.stable_session_id,
                token="editor-test-secret",
                code=r"""
import marimo as mo

print(mo._agents.send((1, 2), to="offline-agent"))
print(mo._agents.broadcast("é" * 32766 + "\n"))
try:
    mo._agents.broadcast("é" * 32766 + "\nx")
except ValueError as error:
    print(error)
print(mo._agents.broadcast("after validation"))
""",
                stdout=io.StringIO(),
                stderr=io.StringIO(),
                stream=False,
            )
            assert result.success, (
                result.stdout,
                result.stderr,
                result.output,
            )
            targeted, broadcast, error, final = result.stdout.splitlines()
            assert len({targeted, broadcast, final}) == 3
            assert "65,536" in error
            custom = (
                json.loads(event.data)
                for event in events
                if event.name == "custom"
            )
            for message_id, data in (
                (targeted, {"message": [1, 2], "to": "offline-agent"}),
                (broadcast, {"message": "é" * 32766 + "\n", "to": None}),
                (final, {"message": "after validation", "to": None}),
            ):
                event = next(custom)
                assert event["request_id"] == message_id
                assert event["custom"] == {
                    "type": "marimo.agents.message.v1",
                    "data": data,
                }


@pytest.mark.skipif(
    os.name != "posix", reason="The stub executable uses a POSIX shebang."
)
def test_detached_delivery_replacement_and_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inbox = tmp_path / "inbox.jsonl"
    binary = tmp_path / "bin" / "codex"
    binary.parent.mkdir()
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "if sys.argv[1:4] == ['app-server', 'daemon', 'version']:\n"
        "    print(json.dumps({'status': 'running'}))\n"
        "elif sys.argv[1:] == ['queue', '--help']:\n"
        "    print('Queue help')\n"
        "else:\n"
        f"    with open({str(inbox)!r}, 'a', encoding='utf-8') as output:\n"
        "        output.write(json.dumps({'thread': sys.argv[3], 'message': sys.argv[5]}) + '\\n')\n"
    )
    binary.chmod(0o700)
    monkeypatch.setenv(
        "PATH", f"{binary.parent}{os.pathsep}{os.environ['PATH']}"
    )
    store = ConnectionStore(tmp_path / "state" / "connections-v1")
    monkeypatch.setattr(commands, "ConnectionStore", lambda: store)
    owner = ProcessHandle.capture(os.getpid())
    original_detect = CodexHarness.detect

    def detect(
        self: CodexHarness,
        env: Mapping[str, str],
        *,
        process: ProcessHandle | None = None,
        check_ready: bool = True,
    ) -> DeliveryTarget | None:
        return original_detect(
            self, env, process=process or owner, check_ready=check_ready
        )

    monkeypatch.setattr(CodexHarness, "detect", detect)
    for key in (
        "CLAUDE_PID",
        "CLAUDE_CODE_MESSAGING_SOCKET",
        "CLAUDE_CODE_MESSAGING_TOKEN",
        "OPENCODE_TERMINAL",
        "OPENCODE",
    ):
        monkeypatch.delenv(key, raising=False)
    runner = CliRunner()
    records = []
    with pair_test_server(tmp_path, token="editor-test-secret") as server:
        arguments = [
            "--url",
            server.url,
            "--notebook",
            server.notebook_id,
        ]
        try:
            for thread, selection in (
                ("first", ["--session", server.notebook_id]),
                (
                    "editor",
                    [
                        "--url",
                        server.url,
                        "--session",
                        server.stable_session_id,
                        "--token",
                        "editor-test-secret",
                    ],
                ),
                (
                    "second",
                    [
                        "--url",
                        server.url,
                        "--notebook",
                        server.notebook_id,
                    ],
                ),
            ):
                connection_arguments = [
                    *selection,
                    "--harness",
                    "codex",
                    "--pid",
                    str(owner.pid),
                ]
                monkeypatch.setenv("CODEX_SESSION_ID", thread)
                automatic = [
                    "pair",
                    "execute",
                    *selection,
                    "--code",
                    "print('automatic')",
                ]
                result = runner.invoke(
                    cli_main,
                    automatic
                    if thread == "first"
                    else ["pair", "connect", *connection_arguments],
                )
                assert result.exit_code == 0, result.output
                record = store.load(
                    connection_identity(server.notebook_id, "codex", thread)
                )
                assert record is not None
                assert (record.harness_pid, record.harness_start) == (
                    owner.pid,
                    owner.started,
                )
                assert record.forwarder.alive()
                records.append(record)
                if thread == "first":
                    again = runner.invoke(cli_main, automatic)
                    assert again.exit_code == 0, again.output
                    assert json.loads(again.stdout)["stdout"] == "automatic\n"
                    assert store.load(record.identity) == record

            def send(payload: object) -> None:
                request = urllib.request.Request(
                    f"{server.url}/api/pair/notebooks/{server.stable_session_id}/messages",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": "Bearer editor-test-secret",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(request, timeout=5) as response:
                    assert response.status == 202

            send(
                {
                    "type": "cell-output",
                    "code": "1/0",
                    "output": {
                        "message": "division by zero",
                        "traceback": "full\ntraceback",
                    },
                }
            )
            first = wait_messages(inbox, 3)
            assert {message["thread"] for message in first} == {
                "first",
                "second",
                "editor",
            }
            assert first[0]["message"] == first[1]["message"]

            large = {"lens": "😀" * 10000}
            send(large)
            messages = wait_messages(inbox, 6)
            references = []
            for message in messages[3:]:
                assert len(message["message"].encode("utf-8")) <= 8192
                path = Path(
                    message["message"].rsplit(
                        "Complete JSON agent message: ", 1
                    )[1][:-1]
                )
                assert json.loads(path.read_text(encoding="utf-8")) == large
                references.append(path)
            assert references[0] != references[1]

            def run_cell(code: str) -> None:
                result = execute(
                    url=server.url,
                    session_id=server.stable_session_id,
                    token="editor-test-secret",
                    code=f"import marimo as mo\n{code}",
                    stdout=io.StringIO(),
                    stderr=io.StringIO(),
                    stream=False,
                )
                assert result.success, (result.stdout, result.stderr)

            target_id = records[0].identity
            host = resolve_host(server.url)
            with ExitStack() as stack:
                streams = []
                for record in records[:2]:
                    response = stack.enter_context(
                        closing(
                            open_events(
                                url=host.url,
                                notebook=server.notebook_id,
                                token=host.token,
                                identity=record.identity,
                                name="Observer",
                                read_timeout=5,
                            )
                        )
                    )
                    events = iter_sse(response)
                    assert any(event.name == "ready" for event in events)
                    streams.append(events)

                run_cell(
                    f'mo._agents.send("targeted message", to={target_id!r}, sender="Lens")'
                )
                targeted = wait_messages(inbox, 7)[6]
                assert targeted["thread"] == "first"
                assert targeted["message"].endswith(
                    "Sender (unverified): Lens\ntargeted message"
                )

                run_cell('mo._agents.broadcast("broadcast message")')
                broadcast = wait_messages(inbox, 10)[7:]
                assert {message["thread"] for message in broadcast} == {
                    "first",
                    "second",
                    "editor",
                }
                assert all(
                    message["message"].endswith("\nbroadcast message")
                    for message in broadcast
                )

                for events in streams:
                    custom = (
                        json.loads(event.data)["custom"]["data"]
                        for event in events
                        if event.name == "custom"
                    )
                    assert next(custom) == {
                        "message": "targeted message",
                        "to": target_id,
                        "sender": "Lens",
                    }
                    assert next(custom) == {
                        "message": "broadcast message",
                        "to": None,
                    }

            previous = records[-1]
            result = runner.invoke(
                cli_main, ["pair", "connect", *connection_arguments]
            )
            assert result.exit_code == 0, result.output
            replacement = store.load(previous.identity)
            assert replacement is not None
            assert replacement.forwarder.alive()
            records.append(replacement)
            assert not previous.forwarder.alive()

            result = runner.invoke(
                cli_main,
                ["pair", "execute", *arguments, "-c", "print('connected')"],
            )
            assert result.exit_code == 0, result.output
            assert json.loads(result.stdout)["stdout"] == "connected\n"

            replacement.forwarder.stop()
            result = runner.invoke(
                cli_main,
                [
                    "pair",
                    "execute",
                    *arguments,
                    "-c",
                    "print('still executes')",
                ],
            )
            assert result.exit_code == 0, result.output
            result = runner.invoke(
                cli_main,
                ["pair", "detach", "--notebook", server.notebook_id],
            )
            assert result.exit_code == 0, result.output
            assert store.load(replacement.identity) is None
            for path in references:
                assert json.loads(path.read_text(encoding="utf-8")) == large
        finally:
            for record in records:
                record.forwarder.stop()
                with store.locked(record.identity):
                    store.remove(record)


def test_failed_start_removes_record(tmp_path: Path) -> None:
    from marimo._cli.pair.client import PairError
    from marimo._cli.pair.forwarder import ForwarderConfig, start_forwarder

    identity = connection_identity("s_one", "codex", "thread")
    config = ForwarderConfig(
        # The child rejects port zero before opening a socket.
        "http://127.0.0.1:0",
        "s_one",
        identity,
        "private-token",
        DeliveryTarget(
            "codex",
            "thread",
            "Codex",
            process=ProcessHandle.capture(os.getpid()),
        ),
    )
    store = ConnectionStore(tmp_path)
    with store.locked(identity):
        with pytest.raises(PairError, match="could not attach"):
            start_forwarder(config, store)
    assert store.load(identity) is None
    assert "private-token" not in "".join(
        path.read_text() for path in tmp_path.glob("*.json")
    )


def test_subprocess_reconnect_replays_messages_and_server_detach(
    tmp_path: Path,
) -> None:
    with pair_test_server(tmp_path) as server:
        host = resolve_host(server.url)
        observer = open_events(
            url=host.url,
            notebook=server.notebook_id,
            token=host.token,
            identity="observer",
            name="Replay observer",
            read_timeout=10,
        )
        events = iter_sse(observer)
        for event in events:
            if event.name == "ready":
                break
        config = ForwarderConfig(
            host.url,
            server.notebook_id,
            "replay-test",
            host.token,
            DeliveryTarget(
                "test",
                "replay-conversation",
                "Replay test",
                process=ProcessHandle.capture(os.getpid()),
            ),
        )
        process = subprocess.Popen(
            [sys.executable, "-m", "tests._cli._pair_replay", str(tmp_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert process.stdin is not None
        process.stdin.write(msgspec.json.encode(config) + b"\n")
        process.stdin.flush()

        def attachment() -> str:
            for event in events:
                if event.name == "attachment":
                    value = json.loads(event.data)["attachment"]
                    if value.get("identity") == config.identity:
                        identity = value["id"]
                        assert isinstance(identity, str)
                        return identity
            raise AssertionError("No forwarder attachment")

        def send(message: str) -> None:
            request = urllib.request.Request(
                f"{server.url}/api/pair/notebooks/{server.stable_session_id}/messages",
                method="POST",
                data=json.dumps(message).encode(),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                assert response.status == 202

        assert process.stdout is not None
        output = process.stdout

        def receive() -> bytes:
            lines: queue.Queue[bytes] = queue.Queue(maxsize=1)
            reader = threading.Thread(
                target=lambda: lines.put(output.readline()), daemon=True
            )
            reader.start()
            try:
                line = lines.get(timeout=10)
            except queue.Empty:
                line = b""
            if line:
                return line
            if process.poll() is None:
                process.kill()
            reader.join(timeout=5)
            _, stderr = process.communicate(timeout=5)
            raise AssertionError(
                "Replay subprocess did not respond:\n"
                + stderr.decode(errors="replace")
            )

        try:
            assert receive() in (b"attached\n", b"attached\r\n")
            first_id = attachment()
            send("before drop")
            wait_messages(tmp_path / "inbox.jsonl", 1)
            process.stdin.write(b"drop\n")
            process.stdin.flush()
            cursor = json.loads(receive())["cursor"]
            assert isinstance(cursor, str)
            assert cursor
            # The observer keeps the producer guard satisfied during the gap.
            send("during gap")
            process.stdin.write(b"resume\n")
            process.stdin.flush()
            second_id = attachment()
            assert second_id != first_id
            wait_messages(tmp_path / "inbox.jsonl", 2)
            send("after reconnect")
            messages = wait_messages(tmp_path / "inbox.jsonl", 3)
            assert [
                message["message"].rsplit("\n", 1)[1] for message in messages
            ] == ["before drop", "during gap", "after reconnect"]
            request = urllib.request.Request(
                f"{server.url}/api/pair/notebooks/{server.stable_session_id}/attachments/detach",
                method="POST",
                data=json.dumps({"attachment_id": second_id}).encode(),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                assert response.status == 204
            stdout, stderr = process.communicate(timeout=10)
            assert process.returncode == 0, stderr.decode()
            assert stdout == b""
        finally:
            observer.close()
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)
