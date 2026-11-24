# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import io
import json
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from typing import TYPE_CHECKING

import msgspec

from marimo._cli.pair.client import (
    execute,
    iter_sse,
    open_response,
    resolve_host,
)
from marimo._core import protocol
from tests._cli._pair_server import pair_test_server

if TYPE_CHECKING:
    from pathlib import Path


def test_agent_connections_from_notebook(tmp_path: Path) -> None:
    changes = tmp_path / "changes.jsonl"
    busy = tmp_path / "busy"
    release = tmp_path / "release"
    old_callback = tmp_path / "old-callback"

    with pair_test_server(tmp_path) as server, ExitStack() as streams:
        host = resolve_host(server.url)
        notebook_url = f"{host.url}/notebooks/{server.notebook_id}"

        def run(code: str) -> str:
            result = execute(
                url=server.url,
                session_id=server.notebook_id,
                token=host.token,
                code="import json\nfrom pathlib import Path\nimport marimo as mo\n"
                + code,
                stdout=io.StringIO(),
                stderr=io.StringIO(),
                stream=False,
            )
            assert result.success, result.stderr
            return result.stdout.strip()

        def connection_list() -> list[list[str]]:
            return msgspec.json.decode(
                run(
                    "print(json.dumps([(a.id, a.name) for a in mo._agents.list()]))"
                ),
                type=list[list[str]],
            )

        def attach(identity: str | None, name: str) -> str:
            headers = {
                "Authorization": f"Bearer {host.token}",
                "Marimo-Attachment-Kind": "agent",
                "Marimo-Attachment-Name": name,
            }
            if identity is not None:
                headers["Marimo-Attachment-Identity"] = identity
            stream = streams.enter_context(
                closing(
                    open_response(
                        method="GET",
                        url=f"{notebook_url}/events?kinds=attachment",
                        headers=headers,
                        body=None,
                        read_timeout=10,
                    )
                )
            )
            matches = []
            for event in iter_sse(stream):
                if event.name == "ready":
                    break
                attachment = msgspec.json.decode(
                    event.data, type=protocol.AttachmentMessage
                ).attachment
                if attachment.identity == identity:
                    matches.append(attachment.id)
            assert matches
            return matches[-1]

        def detach(attachment_id: str) -> None:
            request = urllib.request.Request(
                f"{server.url}/api/pair/notebooks/{server.stable_session_id}/attachments/detach",
                method="POST",
                data=json.dumps({"attachment_id": attachment_id}).encode(),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                assert response.status == 204

        def received() -> list[list[str]]:
            if not changes.exists():
                return []
            return [
                msgspec.json.decode(line, type=list[str])
                for line in changes.read_text().splitlines()
            ]

        assert connection_list() == []
        attach(None, "Anonymous")
        a = attach("a", "Agent A")
        assert connection_list() == [["a", "Agent A"]]
        run(
            f"""
def changed(agents):
    identities = [agent.id for agent in agents]
    with Path({str(changes)!r}).open("a") as output:
        print(json.dumps(identities), file=output)
    if identities == ["b", "a"]:
        unsubscribe()
        unsubscribe()

unsubscribe = mo._agents.subscribe_connections(changed)
"""
        )
        duplicate = attach("a", "Agent A")
        attach("b", "Agent B")
        detach(a)
        assert connection_list() == [["a", "Agent A"], ["b", "Agent B"]]
        assert received() == [["a", "b"]]

        with ThreadPoolExecutor() as executor:
            future = executor.submit(
                run,
                f"""
import time
Path({str(busy)!r}).touch()
deadline = time.monotonic() + 10
while not Path({str(release)!r}).exists():
    if time.monotonic() >= deadline:
        raise TimeoutError("The test did not release the busy kernel")
    time.sleep(0.01)
print(json.dumps([agent.id for agent in mo._agents.list()]))
""",
            )
            try:
                deadline = time.monotonic() + 10
                while not busy.exists():
                    if future.done():
                        raise AssertionError(future.result())
                    assert time.monotonic() < deadline
                    time.sleep(0.01)
                detach(duplicate)
                a = attach("a", "Agent A")
                assert received() == [["a", "b"]]
            finally:
                release.touch()
            assert json.loads(future.result(timeout=10)) == ["a", "b"]

        assert connection_list() == [["b", "Agent B"], ["a", "Agent A"]]
        assert received() == [["a", "b"], ["b"], ["b", "a"]]
        before = received()
        detach(a)
        assert connection_list() == [["b", "Agent B"]]
        assert received() == before
        run(
            "mo._agents.subscribe_connections("
            f"lambda agents: Path({str(old_callback)!r}).touch())"
        )

        restart = urllib.request.Request(
            f"{notebook_url}/runtime/restart",
            method="POST",
            headers={
                "Authorization": f"Bearer {host.token}",
                "Idempotency-Key": "restart",
            },
        )
        with urllib.request.urlopen(restart, timeout=5) as response:
            assert response.status == 202
            runtime_id = msgspec.json.decode(
                response.read(), type=protocol.Runtime
            ).id

        with closing(
            open_response(
                method="GET",
                url=f"{notebook_url}/events?kinds=runtime",
                headers={"Authorization": f"Bearer {host.token}"},
                body=None,
                read_timeout=10,
            )
        ) as stream:
            for event in iter_sse(stream):
                if event.name == "runtime":
                    runtime = msgspec.json.decode(
                        event.data, type=protocol.RuntimeMessage
                    ).runtime
                    if runtime.id == runtime_id and isinstance(
                        runtime.state, protocol.RuntimeReady
                    ):
                        break
            else:
                raise AssertionError("The replacement kernel did not start")

        assert connection_list() == [["b", "Agent B"]]
        assert received() == before
        attach("c", "Agent C")
        assert connection_list() == [["b", "Agent B"], ["c", "Agent C"]]
        assert not old_callback.exists()
