# Copyright 2026 Marimo. All rights reserved.
"""Host API authorization, event streams, and commands."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import msgspec
import pytest
from starlette.routing import Route
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from marimo._core import backend as be, protocol
from marimo._core.errors import Invalid, NotFound
from marimo._core.host import Host
from marimo._core.notebook import Notebook
from marimo._core.protocol import ProjectMessage
from marimo._core.result import Err, Ok
from marimo._core.run_log import RetentionPolicy
from marimo._core.stream import RoutedEvent, event_name
from marimo._messaging.notification import FocusCellNotification
from marimo._server.host import (
    HOST_API_PATH,
    api as api_module,
    notebook_api,
)
from marimo._server.host.bridge import SessionBridge
from marimo._server.host.context import HostContext
from marimo._server.host.events import MarimoEvent, MarimoMessage
from marimo._server.main import create_starlette_app
from marimo._server.models.home import MarimoFile
from marimo._server.workspace import FixedFilesWorkspace, SingleFileWorkspace
from marimo._session.notebook import AppFileManager
from tests._core.conftest import (
    ScriptedBackend,
    add_notebook,
    adopt_runtime,
    current_model,
    make_notebook,
    project,
    record,
    runtime_id_of,
    slider,
    subscribe_models,
)
from tests._server.host.drive import (
    AUTHORITY,
    LOOPBACK,
    PORT,
    Response,
    finished,
    position,
    request,
    socket_snapshot,
    until_ready,
    wait_for,
    with_client_address,
)
from tests._server.mocks import (
    get_mock_session_manager,
    get_starlette_server_state_init,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from starlette.applications import Starlette

    from marimo._core.stream import Sink

TOKEN = "record-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


async def analyzed(notebook: Notebook) -> protocol.Analysis:
    """Wait for the notebook's analysis, which runs off the event loop."""
    deadline = asyncio.get_running_loop().time() + 5
    while notebook.analysis is None:
        if asyncio.get_running_loop().time() > deadline:
            raise TimeoutError("the notebook was not analyzed")
        await asyncio.sleep(0.01)
    return notebook.analysis


def key(value: str) -> dict[str, str]:
    return {**AUTH, "Idempotency-Key": value}


class Harness:
    def __init__(
        self, app: Starlette, bridge: SessionBridge, root: Path
    ) -> None:
        self.app = app
        self.bridge = bridge
        self.root = root
        self.now = 0.0
        self.host.clock = lambda: self.now
        self.backends: dict[str, ScriptedBackend] = {}

    @property
    def host(self) -> Host:
        return self.bridge.host

    @property
    def notebook_id(self) -> str:
        (notebook,) = [
            n for n in self.host.notebooks.values() if n.path == "forecasts.py"
        ]
        return notebook.id

    def backend(self) -> ScriptedBackend:
        return self.backends[self.notebook_id]

    async def running(self) -> str:
        """Start a runtime and simulate the backend's running update."""
        response = await finished(
            self.app,
            "PUT",
            f"/notebooks/{self.notebook_id}/runtime",
            headers=key("start"),
            body=b"{}",
        )
        assert response.status == 202, response.body
        (await self.host.notebook(self.notebook_id)).observe(
            be.Running(
                runtime_id_of(await self.host.notebook(self.notebook_id)),
                "0.25.0",
            )
        )
        return self.notebook_id


@pytest.fixture
def harness(
    tmp_path: Path,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> Harness:
    (tmp_path / "forecasts.py").write_text(
        "import marimo\napp = marimo.App()\n"
    )
    workspace = FixedFilesWorkspace(
        [MarimoFile(name="forecasts.py", path=str(tmp_path / "forecasts.py"))],
        directory=str(tmp_path),
    )
    app = create_starlette_app(base_url="", enable_auth=True)
    manager = get_mock_session_manager()
    manager.workspace = workspace
    get_starlette_server_state_init(session_manager=manager).apply(app.state)
    bridge = SessionBridge(manager)
    bridge.host.retention = getattr(request, "param", RetentionPolicy())
    harness = Harness(app, bridge, tmp_path)

    def make(notebook_id: str, sink: Sink) -> ScriptedBackend:
        del sink
        backend = ScriptedBackend()
        harness.backends[notebook_id] = backend
        return backend

    monkeypatch.setattr(bridge, "_make_backend", make)
    bridge.index.refresh()
    context = HostContext(bridge=bridge, token=TOKEN, port=PORT)
    context.mutations.receipt_seconds = 30
    context.mutations.clock = lambda: harness.now
    app.state.host_context = context
    return harness


async def test_the_token_the_address_and_the_name_are_all_checked(
    harness: Harness,
) -> None:
    app = harness.app
    assert (await finished(app, "GET", "/events")).status == 401
    assert (
        await finished(
            app, "GET", "/events", headers={"Authorization": "Bearer nope"}
        )
    ).status == 401
    assert (
        await finished(
            app, "GET", "/events", headers=AUTH, client=("10.0.0.5", 1)
        )
    ).status == 403
    assert (
        await finished(
            app, "GET", "/events", headers=AUTH, host="evil.example:1234"
        )
    ).status == 403
    assert (
        await finished(
            app, "GET", "/events", headers=AUTH, host="127.0.0.1:9999"
        )
    ).status == 403
    app.state.host_context = None
    refused = await finished(app, "GET", "/events", headers=AUTH)
    assert refused.status == 404
    assert refused.json()["type"].endswith(":not-found")


async def test_unknown_routes_are_problems(harness: Harness) -> None:
    response = await finished(harness.app, "GET", "/nothing", headers=AUTH)
    assert response.status == 404
    assert response.headers["content-type"] == "application/problem+json"


@pytest.mark.parametrize("root_path", ["", "/mounted"])
def test_a_wrong_method_on_a_known_route_is_a_405_problem(
    harness: Harness,
    root_path: str,
) -> None:
    with TestClient(
        with_client_address(harness.app),
        base_url=f"http://{AUTHORITY}",
        root_path=root_path,
    ) as client:
        response = client.get(
            f"{root_path}{HOST_API_PATH}/notebooks", headers=AUTH
        )
    assert response.status_code == 405
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["type"].endswith(":method-not-allowed")
    assert "POST" in response.headers["allow"]


def _declared_routes() -> dict[str, set[str]]:
    methods: dict[str, set[str]] = {}
    for route in api_module.build_app().routes:
        if not isinstance(route, Route):
            continue
        path = route.path.replace("{id}", "nb-x").replace("{run_id}", "run-x")
        methods.setdefault(path, set()).update(route.methods or set())
    return methods


_DECLARED = _declared_routes()
_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
_UNKNOWN = [
    "/nothing",
    "/notebooks/nb-x/nothing",
    "/events/",
    "/notebooks/",
    "/notebooks/nb-x/runtime/runs/run-x/",
]
_SWEEP = [
    (path, method) for path in [*_DECLARED, *_UNKNOWN] for method in _METHODS
]


@pytest.mark.parametrize(("path", "method"), _SWEEP)
async def test_every_method_on_every_route_is_a_response_not_a_500(
    harness: Harness, path: str, method: str
) -> None:
    response, _, disconnect = request(harness.app, method, path, headers=AUTH)
    await wait_for(response, lambda r: r.status != 0)
    disconnect()
    assert response.status != 500
    if not 200 <= response.status < 300:
        assert response.headers["content-type"] == "application/problem+json"
    if response.status == 405:
        allowed = {m.strip() for m in response.headers["allow"].split(",")}
        assert allowed == _DECLARED[path]


@pytest.mark.parametrize(
    ("host", "status"),
    [
        ("127.attacker.example:1234", 403),
        ("127.1.2.3:1234", 202),
        ("localhost:1234", 202),
        ("LOCALHOST:1234", 202),
        ("[::1]:1234", 202),
        ("[::ffff:127.0.0.1]:1234", 202),
        ("[::1]junk:1234", 403),
        ("[::1", 403),
        ("[::1:1234", 403),
        ("127.0.0.1:" + "1" * 5000, 403),
    ],
)
async def test_only_loopback_names_are_admitted(
    harness: Harness, host: str, status: int
) -> None:
    response = await finished(
        harness.app,
        "PUT",
        f"/notebooks/{harness.notebook_id}/runtime",
        headers=key("start"),
        body=b"{}",
        host=host,
    )
    assert response.status == status


@pytest.mark.parametrize(
    "port",
    ["\xb2", "1234\xb2", "\xb9\xb2\xb3"],
)
def test_latin1_superscripts_are_not_a_port(port: str) -> None:
    from marimo._server.host.auth import host_header_ok

    assert port.isdigit()
    assert host_header_ok(f"127.0.0.1:{port}", PORT) is False


@pytest.mark.parametrize(
    ("authorization", "status"),
    [
        ("Bearer \xe9", 401),
        ("Bearer", 401),
        ("Bearer ", 401),
        ("Basic record-token", 401),
        # An empty update reaches the route only with the host's bearer.
        ("bearer  record-token ", 400),
    ],
)
async def test_malformed_bearers_are_401_problems(
    harness: Harness, authorization: str, status: int
) -> None:
    # The notebook record answers only the host's bearer, never the editor.
    response = await finished(
        harness.app,
        "PATCH",
        f"/notebooks/{harness.notebook_id}",
        headers={"Authorization": authorization, "Idempotency-Key": "update"},
        body=b"{}",
    )
    assert response.status == status
    assert response.headers["content-type"] == "application/problem+json"


# A bare integer is a cursor from a host before this one.
@pytest.mark.parametrize("cursor", ["1", "x", "-1", "1" * 5000, "1 "])
async def test_a_cursor_the_host_did_not_issue_resets_the_stream(
    harness: Harness, cursor: str
) -> None:
    response, _, disconnect = request(
        harness.app,
        "GET",
        "/events",
        headers={**AUTH, "Last-Event-ID": cursor},
    )
    await wait_for(response, until_ready)
    assert response.names() == [
        "reset",
        "host",
        "project",
        "notebook",
        "ready",
    ]
    disconnect()


async def test_an_empty_cursor_is_a_400_problem(harness: Harness) -> None:
    response = await finished(
        harness.app, "GET", "/events", headers={**AUTH, "Last-Event-ID": ""}
    )
    assert response.status == 400
    assert response.json()["type"].endswith(":invalid-request")


async def test_a_call_reads_only_its_own_parts(harness: Harness) -> None:
    nid = await harness.running()
    stopped = await finished(
        harness.app,
        "DELETE",
        f"/notebooks/{nid}/runtime",
        # A header cannot stand in for a path parameter.
        headers={**key("stop"), "Notebook-Id": "missing", "Params": "{}"},
    )
    assert stopped.status == 202, stopped.body
    assert stopped.json()["notebook_id"] == nid


async def test_a_nul_byte_in_a_path_is_a_400_problem(harness: Harness) -> None:
    response = await finished(
        harness.app,
        "POST",
        "/notebooks",
        headers=key("nul"),
        body=json.dumps(
            {
                "project_id": harness.bridge.index.project_id,
                "path": "a\u0000b.py",
            }
        ).encode(),
    )
    assert response.status == 400
    assert response.json()["type"].endswith(":invalid-request")


async def test_a_401_names_the_bearer_scheme(harness: Harness) -> None:
    response = await finished(harness.app, "GET", "/events")
    assert response.status == 401
    assert response.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("path", ["/events", "/notebooks/{id}/events"])
@pytest.mark.parametrize("kinds", ["bogus", "notebook,bogus", "Notebook"])
async def test_an_unknown_kind_filter_is_a_400_problem(
    harness: Harness, path: str, kinds: str
) -> None:
    response = await finished(
        harness.app,
        "GET",
        path.replace("{id}", harness.notebook_id),
        headers=AUTH,
        query=f"kinds={kinds}",
    )
    assert response.status == 400
    assert "bogus" in response.json()["detail"] or kinds == "Notebook"


async def test_an_unknown_request_member_is_a_400_problem(
    harness: Harness,
) -> None:
    response = await finished(
        harness.app,
        "PATCH",
        f"/notebooks/{harness.notebook_id}",
        headers=key("future"),
        body=b'{"name":"Forecasts","future":true}',
    )
    assert response.status == 400
    assert response.json()["type"].endswith(":invalid-request")


async def test_an_empty_update_is_a_400_problem(harness: Harness) -> None:
    response = await finished(
        harness.app,
        "PATCH",
        f"/notebooks/{harness.notebook_id}",
        headers=key("empty"),
        body=b"{}",
    )
    assert response.status == 400
    assert response.json()["type"].endswith(":invalid-request")


async def test_head_on_a_stream_is_a_405_and_attaches_nothing(
    harness: Harness,
) -> None:
    notebook = await harness.host.notebook(harness.notebook_id)
    before = len(notebook._attachments)
    response = await finished(
        harness.app, "HEAD", f"/notebooks/{notebook.id}/events", headers=AUTH
    )
    assert response.status == 405
    assert response.headers["allow"] == "GET"
    assert len(notebook._attachments) == before


async def test_a_failure_inside_a_stream_does_not_restart_the_response(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_event: object) -> bytes:
        raise RuntimeError("frame failed")

    monkeypatch.setattr(api_module, "_frame", broken)
    listeners = len(harness.host._stream._listeners)
    response, task, _ = request(harness.app, "GET", "/events", headers=AUTH)
    # Older Starlette raises the body's error inside an ExceptionGroup.
    with pytest.raises(Exception) as caught:
        await asyncio.wait_for(task, 5)
    assert "frame failed" in repr(caught.value)
    assert response.status == 200
    assert response.body == b""
    assert len(harness.host._stream._listeners) == listeners


async def test_sse_heartbeats_do_not_end_the_subscription(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api_module, "PING_SECONDS", 0.01)
    notebook = await harness.host.notebook(harness.notebook_id)
    response, task, disconnect = request(
        harness.app,
        "GET",
        f"/notebooks/{notebook.id}/events",
        headers=AUTH,
        query="kinds=custom",
    )
    try:
        await wait_for(
            response,
            lambda r: (
                sum(record.get("comment") == "ping" for record in r.records)
                >= 2
            ),
        )
        notebook.emit("test.after-heartbeat", {"value": 42})
        await wait_for(response, lambda r: "custom" in r.names())
        assert [
            record["data"]["custom"]
            for record in response.records
            if record.get("event") == "custom"
        ] == [{"type": "test.after-heartbeat", "data": {"value": 42}}]
    finally:
        disconnect()
        await asyncio.wait_for(task, 5)


async def test_the_catalog_stream_sends_a_snapshot_then_changes(
    harness: Harness,
) -> None:
    response, _, disconnect = request(
        harness.app, "GET", "/events", headers=AUTH
    )
    await wait_for(response, until_ready)
    assert response.names() == [
        "host",
        "project",
        "notebook",
        "ready",
    ]
    assert "id" not in response.records[0]
    cursor = response.records[-1]["id"]

    notebook = await harness.host.notebook(harness.notebook_id)
    notebook.start()
    await wait_for(response, lambda r: r.names()[-1] == "runtime")
    live = response.records[-1]
    assert position(harness.host, live["id"]) > position(harness.host, cursor)
    assert live["data"]["runtime"]["state"]["status"] == "starting"
    assert "time" in live["data"]
    disconnect()


async def test_catalog_refresh_delivers_updates_on_the_event_loop(
    harness: Harness,
) -> None:
    first, first_task, disconnect_first = request(
        harness.app, "GET", "/events", headers=AUTH
    )
    await wait_for(first, until_ready)
    threads: list[int] = []
    unsubscribe = harness.host.subscribe(
        lambda _: threads.append(threading.get_ident())
    )
    new_file = harness.root / "new.py"
    new_file.write_text("import marimo\n")
    harness.bridge.index._workspace = FixedFilesWorkspace(
        [
            MarimoFile(
                name="forecasts.py", path=str(harness.root / "forecasts.py")
            ),
            MarimoFile(name="new.py", path=str(new_file)),
        ],
        directory=str(harness.root),
    )
    second, second_task, disconnect_second = request(
        harness.app, "GET", "/events", headers=AUTH
    )
    try:
        await wait_for(second, until_ready)
        await wait_for(
            first,
            lambda response: any(
                r.get("data", {}).get("notebook", {}).get("path") == "new.py"
                for r in response.records
            ),
        )
        assert threads
        assert set(threads) == {threading.get_ident()}
    finally:
        unsubscribe()
        disconnect_first()
        disconnect_second()
        await asyncio.gather(first_task, second_task)


async def test_types_and_cursors_apply_to_the_stream(harness: Harness) -> None:
    first, _, disconnect = request(
        harness.app, "GET", "/events", headers=AUTH, query="kinds=notebook"
    )
    await wait_for(first, until_ready)
    assert first.names() == ["notebook", "ready"]
    cursor = first.records[-1]["id"]
    disconnect()

    (await harness.host.notebook(harness.notebook_id)).start()
    resumed, _, disconnect = request(
        harness.app,
        "GET",
        "/events",
        headers={**AUTH, "Last-Event-ID": cursor},
    )
    await wait_for(resumed, until_ready)
    assert resumed.names() == ["runtime", "ready"]
    disconnect()


async def test_a_notebook_stream_attaches_the_client(harness: Harness) -> None:
    notebook = await harness.host.notebook(harness.notebook_id)
    await analyzed(notebook)
    response, task, disconnect = request(
        harness.app, "GET", f"/notebooks/{notebook.id}/events", headers=AUTH
    )
    await wait_for(response, until_ready)
    # An empty notebook loads with marimo's one default cell.
    assert response.names() == [
        "notebook",
        "cell",
        "document",
        "analysis",
        "attachment",
        "marimo.breakpoints",
        "marimo.configuration",
        "ready",
    ]
    assert response.records[2]["data"]["document"]["order"] == [
        response.records[1]["data"]["cell"]["id"]
    ]
    assert response.records[4]["data"]["attachment"]["kind"] == "client"

    disconnect()
    await asyncio.wait_for(task, 5)
    assert [
        event_name(e.event)
        for e in harness.host.events(notebook_id=notebook.id)
    ] == [
        "notebook",
        "cell",
        "document",
        "analysis",
        "ready",
    ]

    missing = await finished(
        harness.app, "GET", "/notebooks/nope/events", headers=AUTH
    )
    assert missing.status == 404


IDENTIFIED = {
    **AUTH,
    api_module.ATTACHMENT_IDENTITY: "k1",
    api_module.ATTACHMENT_KIND: "agent",
    api_module.ATTACHMENT_NAME: "Codex",
}


async def attachment_of(
    harness: Harness, headers: dict[str, str]
) -> protocol.Attachment:
    """Open a notebook stream with `headers` and return its attachment."""
    response, task, disconnect = request(
        harness.app,
        "GET",
        f"/notebooks/{harness.notebook_id}/events",
        headers=headers,
        query="kinds=attachment",
    )
    await wait_for(response, until_ready)
    assert response.names() == ["attachment", "ready"]
    message = msgspec.convert(
        response.records[0]["data"], protocol.AttachmentMessage
    )
    disconnect()
    await asyncio.wait_for(task, 5)
    return message.attachment


async def test_attachment_headers_name_the_client(harness: Harness) -> None:
    attachment = await attachment_of(harness, IDENTIFIED)
    assert attachment.identity == "k1"
    assert attachment.kind == "agent"
    assert attachment.name == "Codex"


async def test_simultaneous_streams_start_with_their_own_attachment(
    harness: Harness,
) -> None:
    path = f"/notebooks/{harness.notebook_id}/events"
    streams = {
        name: request(
            harness.app,
            "GET",
            path,
            headers={**IDENTIFIED, api_module.ATTACHMENT_NAME: name},
            query="kinds=attachment",
        )
        for name in ("first", "second")
    }
    try:
        for name, (response, _, _) in streams.items():
            await wait_for(response, until_ready)
            snapshot = response.records[: response.names().index("ready")]
            assert snapshot[-1]["data"]["attachment"]["name"] == name
    finally:
        for _, _, disconnect in streams.values():
            disconnect()
        await asyncio.gather(*(task for _, task, _ in streams.values()))


async def test_an_empty_attachment_name_is_null(harness: Harness) -> None:
    attachment = await attachment_of(
        harness, {**AUTH, api_module.ATTACHMENT_NAME: ""}
    )
    assert attachment.name is None


async def test_a_reconnect_with_one_identity_attaches_fresh(
    harness: Harness,
) -> None:
    path = f"/notebooks/{harness.notebook_id}/events"
    first, first_task, disconnect_first = request(
        harness.app, "GET", path, headers=IDENTIFIED, query="kinds=attachment"
    )
    await wait_for(first, until_ready)
    cursor = first.records[-1]["id"]
    old = first.records[0]["data"]["attachment"]
    disconnect_first()
    await asyncio.wait_for(first_task, 5)
    assert "attachment" not in [
        event_name(e.event) for e in harness.host.events()
    ]

    second, second_task, disconnect_second = request(
        harness.app,
        "GET",
        path,
        headers={**IDENTIFIED, "Last-Event-ID": cursor},
        query="kinds=attachment",
    )
    await wait_for(second, until_ready)
    assert second.names() == ["attachment.removed", "attachment", "ready"]
    assert second.records[0]["data"]["id"] == old["id"]
    new = second.records[1]["data"]["attachment"]
    assert new["identity"] == old["identity"] == "k1"
    assert new["id"] != old["id"]

    disconnect_second()
    await asyncio.wait_for(second_task, 5)


@pytest.fixture
async def model_notebook(harness: Harness) -> tuple[Notebook, ScriptedBackend]:
    host = Host(operations=["model.write", "model.call", "model.send"])
    host.update_project(project())
    backend = ScriptedBackend()
    notebook = await add_notebook(
        host,
        msgspec.structs.replace(record(), operations=tuple(host.operations)),
        backend,
    )
    harness.bridge.host = host
    harness.app.state.host_context = HostContext(
        bridge=harness.bridge, token=TOKEN, port=PORT
    )
    adopt_runtime(notebook)
    return notebook, backend


async def test_model_write_waits_for_confirmation(
    harness: Harness, model_notebook: tuple[Notebook, ScriptedBackend]
) -> None:
    notebook, backend = model_notebook
    runtime = runtime_id_of(notebook)
    host = harness.host
    model = slider()
    notebook.observe(be.ModelPublished(runtime, model))
    first = subscribe_models(host, notebook)
    second = subscribe_models(host, notebook)

    async def write(token: str, value: protocol.JsonValue) -> Response:
        return await finished(
            harness.app,
            "PATCH",
            f"/notebooks/{notebook.id}/models/{model.id}",
            headers=key(token),
            body=msgspec.json.encode({"state": {"value": value}}),
        )

    malformed = await finished(
        harness.app,
        "PATCH",
        f"/notebooks/{notebook.id}/models/{model.id}",
        headers=key("malformed"),
        body=msgspec.json.encode(
            {"state": {}, "buffer_paths": [["value"]], "buffers": ["AQI=\n"]}
        ),
    )
    assert malformed.status == 400
    assert backend.writes.empty()
    retry = asyncio.create_task(write("change", 4))
    for token, value in (("change", 4), ("noop", 4), ("invalid", "abc")):
        response = asyncio.create_task(write(token, value))
        command = await asyncio.wait_for(backend.writes.get(), 2)
        assert command.model_id == model.id
        assert command.state == {"value": value}
        assert command.request_id == token
        assert not response.done()
        if token == "invalid":
            notebook.observe(
                be.ModelWriteResult(
                    runtime, command.id, Err(Invalid("Expected a number"))
                )
            )
            assert (await response).status == 400
        else:
            notebook.observe(
                be.ModelWriteResult(runtime, command.id, Ok({"value": 4}))
            )
            result = await response
            assert result.status == 200
            assert result.json() == {
                "state": {"value": 4},
                "version": 2,
                "patched": token == "change",
            }

    assert (await retry).json() == {
        "state": {"value": 4},
        "version": 2,
        "patched": True,
    }
    assert (await write("change", 4)).status == 200
    assert (await write("change", 5)).status == 409
    assert backend.writes.empty()
    assert first == second
    (patch,) = first
    assert isinstance(patch.event, protocol.ModelPatchedEvent)
    assert patch.event.data.request_id == "change"
    assert patch.event.record.state == {"value": 4}
    assert patch.run_id is None
    assert current_model(host, notebook).state == {"value": 4}


async def test_model_call_retry_returns_private_result(
    harness: Harness, model_notebook: tuple[Notebook, ScriptedBackend]
) -> None:
    notebook, backend = model_notebook
    runtime = runtime_id_of(notebook)
    table = protocol.Model(
        id=protocol.ModelId("table"),
        contract="marimo.ui.table.v1",
        config={},
        state={"selection": []},
    )
    notebook.observe(be.ModelPublished(runtime, table))
    host = harness.host
    initial = host.events(notebook_id=notebook.id)
    cursor = initial[-1].event.id
    assert isinstance(cursor, str)
    live: list[RoutedEvent] = []
    host.subscribe(live.append, notebook_id=notebook.id)
    path = f"/notebooks/{notebook.id}/models/{table.id}/calls/search"
    args = {"page_number": 0, "page_size": 10, "query": "apple"}

    async def search() -> Response:
        return await finished(
            harness.app,
            "POST",
            path,
            headers=key("page"),
            body=msgspec.json.encode(args),
        )

    first = asyncio.create_task(search())
    command = await asyncio.wait_for(backend.model_calls.get(), 2)
    assert command.model_id == table.id
    assert command.function == "search"
    assert command.args == args
    assert command.request_id == "page"
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(first, timeout=0)

    retry = asyncio.create_task(search())
    conflict = await finished(
        harness.app,
        "POST",
        path,
        headers=key("page"),
        body=b'{"query":"pear"}',
    )
    assert conflict.status == 409
    page: dict[str, protocol.JsonValue] = {
        "data": '[{"fruit":"apple"}]',
        "total_rows": 1,
    }
    notebook.observe(be.ModelCallResult(runtime, command.id, Ok(page)))
    response = await retry
    assert response.status == 200
    assert response.json() == page
    page["total_rows"] = 0
    assert (await search()).json()["total_rows"] == 1
    assert backend.model_calls.empty()
    assert live == []
    assert host.events(notebook_id=notebook.id) == initial
    assert host.events(cursor, notebook_id=notebook.id) == [initial[-1]]


async def test_model_call_distinguishes_null_from_failure(
    harness: Harness, model_notebook: tuple[Notebook, ScriptedBackend]
) -> None:
    notebook, backend = model_notebook
    runtime = runtime_id_of(notebook)
    model = protocol.Model(
        id=protocol.ModelId("widget"),
        contract="example.v1",
        config={},
        state={},
    )
    notebook.observe(be.ModelPublished(runtime, model))
    path = f"/notebooks/{notebook.id}/models/{model.id}/calls"

    async def invoke(function: str) -> Response:
        return await finished(
            harness.app,
            "POST",
            f"{path}/{function}",
            headers=key(function),
            body=b"{}",
        )

    first = asyncio.create_task(invoke("clear"))
    clear = await asyncio.wait_for(backend.model_calls.get(), 2)
    second = asyncio.create_task(invoke("missing"))
    missing = await asyncio.wait_for(backend.model_calls.get(), 2)
    notebook.observe(
        be.ModelCallResult(
            runtime, missing.id, Err(NotFound("Unknown function"))
        )
    )
    failure = await second
    assert failure.status == 404
    assert failure.json()["type"].endswith(":not-found")
    assert not first.done()
    notebook.observe(be.ModelCallResult(runtime, clear.id, Ok(None)))
    response = await first
    assert response.status == 200
    assert response.body == b"null"
    assert response.headers["content-type"] == "application/json"


async def test_model_send_acknowledges_only_queue_admission(
    harness: Harness, model_notebook: tuple[Notebook, ScriptedBackend]
) -> None:
    notebook, backend = model_notebook
    model = protocol.Model(
        id=protocol.ModelId("counter-1"),
        contract="anywidget.v1",
        config={},
        state={"count": 4},
    )
    notebook.observe(be.ModelPublished(runtime_id_of(notebook), model))
    initial = harness.host.events(notebook_id=notebook.id)
    live: list[RoutedEvent] = []
    harness.host.subscribe(live.append, notebook_id=notebook.id)

    async def send(token: str, body: bytes) -> Response:
        return await finished(
            harness.app,
            "POST",
            f"/notebooks/{notebook.id}/models/{model.id}/messages",
            headers=key(token),
            body=body,
        )

    for body in (
        b"{}",
        b'{"content":{},"buffers":["!"]}',
        msgspec.json.encode({"content": {}, "buffers": ["AQI=\n"]}),
        b'{"content":{},"extra":1}',
    ):
        assert (await send("invalid", body)).status == 400
    assert backend.model_messages.empty()

    payload = b'{"content":{"action":"read_count"},"buffers":["AQID","BA=="]}'
    for _ in range(2):
        response = await send("read", payload)
        assert (response.status, response.body) == (202, b"")
    assert backend.model_messages.qsize() == 1

    # The queue is full. A rejected attempt must not reserve its key.
    next_payload = b'{"content":null}'
    assert (await send("next", next_payload)).status == 409
    model_id, message, token = backend.model_messages.get_nowait()
    assert (model_id, token) == (model.id, "read")
    assert message.content == {"action": "read_count"}
    assert message.buffers == ("AQID", "BA==")
    assert (await send("next", next_payload)).status == 202
    assert backend.model_messages.get_nowait()[1] == protocol.ModelSendRequest(
        content=None
    )
    assert live == []
    assert harness.host.events(notebook_id=notebook.id) == initial


async def test_retrying_emit_publishes_once(harness: Harness) -> None:
    nid = harness.notebook_id
    cursor = harness.host.events(notebook_id=nid)[-1].event.id
    assert isinstance(cursor, str)
    body = {"type": "example.message", "data": {"text": "hello"}}
    for _ in range(2):
        response = await finished(
            harness.app,
            "POST",
            f"/notebooks/{nid}/emit",
            headers=key("emit-1"),
            body=msgspec.json.encode(body),
        )
        assert (response.status, response.body) == (204, b"")

    (message,) = [
        record.event.data
        for record in harness.host.events(cursor, notebook_id=nid)
        if isinstance(record.event, protocol.CustomEvent)
    ]
    assert msgspec.to_builtins(message.custom) == body
    assert message.request_id == "emit-1"


@pytest.mark.parametrize(
    "body",
    [
        b'{"type":"","data":null}',
        b'{"type":"example.message","data":null,"to":[]}',
    ],
)
async def test_invalid_emit_publishes_nothing(
    harness: Harness, body: bytes
) -> None:
    cursor = harness.host.events(notebook_id=harness.notebook_id)[-1].event.id
    assert isinstance(cursor, str)
    response = await finished(
        harness.app,
        "POST",
        f"/notebooks/{harness.notebook_id}/emit",
        headers=key("invalid"),
        body=body,
    )

    assert response.status == 400
    assert response.json()["type"] == "urn:marimo:problem:invalid-request"
    assert all(
        not isinstance(e.event, protocol.CustomEvent)
        for e in harness.host.events(cursor, notebook_id=harness.notebook_id)
    )


async def test_emit_to_an_unknown_notebook_is_not_found(
    harness: Harness,
) -> None:
    response = await finished(
        harness.app,
        "POST",
        "/notebooks/missing/emit",
        headers=key("missing"),
        body=b'{"type":"example.message","data":null}',
    )

    assert response.status == 404
    assert response.json()["type"] == "urn:marimo:problem:not-found"


async def test_custom_events_use_their_own_sse_kind(
    harness: Harness,
) -> None:
    notebook = await harness.host.notebook(harness.notebook_id)
    path = f"/notebooks/{notebook.id}/events"
    custom, custom_task, disconnect_custom = request(
        harness.app, "GET", path, headers=AUTH, query="kinds=custom"
    )
    attachments, attach_task, disconnect_attach = request(
        harness.app, "GET", path, headers=AUTH, query="kinds=attachment"
    )
    await wait_for(custom, until_ready)
    await wait_for(attachments, until_ready)

    notebook.emit("marimo.test", {"hello": 1})
    await wait_for(custom, lambda response: "custom" in response.names())
    frame = next(r for r in custom.records if r.get("event") == "custom")
    message = msgspec.convert(frame["data"], protocol.CustomMessage)
    assert message.custom == protocol.Custom(
        type="marimo.test", data={"hello": 1}
    )
    assert "custom" not in attachments.names()

    disconnect_custom()
    disconnect_attach()
    await asyncio.gather(custom_task, attach_task)


@pytest.mark.parametrize(
    ("header", "value"),
    [
        (api_module.ATTACHMENT_IDENTITY, ""),
        (api_module.ATTACHMENT_KIND, "Agent"),
        (api_module.ATTACHMENT_NAME, "n" * 257),
    ],
)
async def test_invalid_attachment_headers_are_rejected(
    harness: Harness, header: str, value: str
) -> None:
    response = await finished(
        harness.app,
        "GET",
        f"/notebooks/{harness.notebook_id}/events",
        headers={**AUTH, header: value},
    )
    assert response.status == 400
    body = response.json()
    assert body["type"].endswith(":invalid-request")
    assert body["detail"] == f"{header} is invalid"


async def test_runtime_lifecycle_over_http(harness: Harness) -> None:
    app, nid = harness.app, harness.notebook_id
    path = f"/notebooks/{nid}/runtime"

    started = await finished(app, "PUT", path, headers=key("k1"), body=b"{}")
    assert started.status == 202
    assert started.json()["state"]["status"] == "starting"
    assert harness.backend().calls == [("start", started.json()["id"])]

    again = await finished(app, "PUT", path, headers=key("k2"), body=b"{}")
    assert again.status == 200
    assert again.json()["id"] == started.json()["id"]

    restart = await finished(app, "POST", path + "/restart", headers=key("k3"))
    assert restart.status == 409
    assert restart.json()["type"].endswith(":conflict")

    (await harness.host.notebook(nid)).observe(
        be.Running(runtime_id_of(await harness.host.notebook(nid)), "0.25.0")
    )
    restart = await finished(app, "POST", path + "/restart", headers=key("k4"))
    assert restart.status == 202
    assert restart.json()["state"]["status"] == "starting"
    assert restart.json()["id"] != started.json()["id"]

    (await harness.host.notebook(nid)).observe(
        be.Exited(runtime_id_of(await harness.host.notebook(nid)))
    )
    (await harness.host.notebook(nid)).observe(
        be.Running(runtime_id_of(await harness.host.notebook(nid)), "0.25.0")
    )
    stopped = await finished(app, "DELETE", path, headers=key("k5"))
    assert stopped.status == 202
    assert stopped.json()["state"]["status"] == "stopping"
    assert stopped.json()["id"] != started.json()["id"]
    assert stopped.json()["id"] == restart.json()["id"]

    (await harness.host.notebook(nid)).observe(
        be.Exited(runtime_id_of(await harness.host.notebook(nid)))
    )
    gone = await finished(app, "DELETE", path, headers=key("k6"))
    assert gone.status == 409
    assert gone.json()["type"].endswith(":no-runtime")


async def test_slow_restart_keeps_its_receipt(harness: Harness) -> None:
    nid = await harness.running()
    notebook = await harness.host.notebook(nid)
    path = f"/notebooks/{nid}/runtime/restart"
    accepted = await finished(
        harness.app, "POST", path, headers=key("restart")
    )
    assert accepted.status == 202

    # The receipt's 30-second window must not begin during shutdown/startup.
    harness.now = 100
    harness.app.state.host_context.mutations.expire()
    notebook.observe(be.Exited(runtime_id_of(notebook)))
    notebook.observe(be.Running(runtime_id_of(notebook), "0.25.0"))
    calls = list(harness.backend().calls)

    retried = await finished(harness.app, "POST", path, headers=key("restart"))
    assert (retried.status, retried.json(), harness.backend().calls) == (
        accepted.status,
        accepted.json(),
        calls,
    )

    harness.now = 129
    retried = await finished(harness.app, "POST", path, headers=key("restart"))
    assert (retried.json(), harness.backend().calls) == (
        accepted.json(),
        calls,
    )
    harness.now = 130
    fresh = await finished(harness.app, "POST", path, headers=key("restart"))
    assert fresh.status == 202
    assert fresh.json()["id"] != accepted.json()["id"]
    assert harness.backend().calls == [*calls, ("stop", accepted.json()["id"])]


@pytest.mark.parametrize(
    ("operation", "failed"),
    [
        ("start", False),
        ("start", True),
        ("stop", False),
        ("restart", False),
        ("restart", True),
    ],
)
async def test_lifecycle_receipts_expire_after_terminal_events(
    harness: Harness, operation: str, failed: bool
) -> None:
    nid = harness.notebook_id
    if operation != "start":
        await harness.running()
    notebook = await harness.host.notebook(nid)
    context = harness.app.state.host_context
    listeners = list(harness.host._stream._listeners)
    method = {"start": "PUT", "stop": "DELETE", "restart": "POST"}[operation]
    path = f"/notebooks/{nid}/runtime"
    if operation == "restart":
        path += "/restart"
    accepted = await finished(
        harness.app, method, path, headers=key("lifecycle")
    )
    assert accepted.status == 202
    for now in (100, 200):
        harness.now = now
        context.mutations.expire()
        calls = list(harness.backend().calls)
        replayed = await finished(
            harness.app, method, path, headers=key("lifecycle")
        )
        assert (replayed.status, replayed.json(), harness.backend().calls) == (
            202,
            accepted.json(),
            calls,
        )
        if operation == "restart" and now == 100:
            notebook.observe(be.Exited(runtime_id_of(notebook)))
    rid = runtime_id_of(notebook)
    notebook.observe(
        be.Exited(rid, "failed" if failed else None)
        if failed or operation == "stop"
        else be.Running(rid)
    )
    assert harness.host._stream._listeners == listeners
    calls = list(harness.backend().calls)
    harness.now = 229
    context.mutations.expire()
    replayed = await finished(
        harness.app, method, path, headers=key("lifecycle")
    )
    assert (replayed.status, replayed.json(), harness.backend().calls) == (
        202,
        accepted.json(),
        calls,
    )
    harness.now = 230
    assert context.mutations.remembered("lifecycle") is None


@pytest.mark.parametrize(
    "operation", ["start", "stop", "restart", "replacement"]
)
async def test_stop_settles_superseded_lifecycle_receipts(
    harness: Harness, operation: str
) -> None:
    nid = harness.notebook_id
    if operation != "start":
        await harness.running()
    notebook = await harness.host.notebook(nid)
    context = harness.app.state.host_context
    listeners = list(harness.host._stream._listeners)
    path = f"/notebooks/{nid}/runtime"
    method = "PUT" if operation == "start" else "DELETE"
    pending_path = path
    if operation in {"restart", "replacement"}:
        method, pending_path = "POST", path + "/restart"
    accepted = await finished(
        harness.app, method, pending_path, headers=key("pending")
    )
    if operation == "replacement":
        notebook.observe(be.Exited(runtime_id_of(notebook)))
    harness.now = 100
    stops = [
        await finished(harness.app, "DELETE", path, headers=key(request_id))
        for request_id in ("stop-1", "stop-2")
    ]
    harness.now = 200
    notebook.observe(be.Exited(runtime_id_of(notebook)))
    assert harness.host._stream._listeners == listeners
    calls = list(harness.backend().calls)
    harness.now = 229
    context.mutations.expire()
    for request_id, verb, url, response in [
        ("pending", method, pending_path, accepted),
        ("stop-1", "DELETE", path, stops[0]),
        ("stop-2", "DELETE", path, stops[1]),
    ]:
        replayed = await finished(
            harness.app, verb, url, headers=key(request_id)
        )
        assert (replayed.status, replayed.json(), harness.backend().calls) == (
            202,
            response.json(),
            calls,
        )
    harness.now = 230
    assert [
        context.mutations.remembered(request_id)
        for request_id in ("pending", "stop-1", "stop-2")
    ] == [None, None, None]


@pytest.mark.parametrize(
    "operation", ["start", "stop", "restart", "start-after-ended"]
)
async def test_synchronous_lifecycle_completion(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    nid = harness.notebook_id
    if operation != "start":
        await harness.running()
    notebook = await harness.host.notebook(nid)
    if operation == "start-after-ended":
        notebook.observe(be.Exited(runtime_id_of(notebook), "failed"))
    backend = harness.backend()
    start, stop = backend.start, backend.stop

    def start_immediately(rid: str) -> None:
        start(rid)
        notebook.observe(be.Running(protocol.RuntimeId(rid)))

    def stop_immediately(rid: str) -> None:
        stop(rid)
        notebook.observe(be.Exited(protocol.RuntimeId(rid)))

    monkeypatch.setattr(backend, "start", start_immediately)
    monkeypatch.setattr(backend, "stop", stop_immediately)
    listeners = list(harness.host._stream._listeners)
    method = "PUT" if operation.startswith("start") else "DELETE"
    path = f"/notebooks/{nid}/runtime"
    if operation == "restart":
        method, path = "POST", path + "/restart"
    accepted = await finished(
        harness.app, method, path, headers=key("immediate")
    )
    assert accepted.status == 202
    assert harness.host._stream._listeners == listeners
    calls = list(backend.calls)
    harness.now = 29
    replayed = await finished(
        harness.app, method, path, headers=key("immediate")
    )
    assert (replayed.status, replayed.json(), backend.calls) == (
        202,
        accepted.json(),
        calls,
    )
    harness.now = 30
    assert (
        harness.app.state.host_context.mutations.remembered("immediate")
        is None
    )


async def test_noop_and_rejected_lifecycle_requests_release_their_listeners(
    harness: Harness,
) -> None:
    nid = await harness.running()
    context = harness.app.state.host_context
    listeners = list(harness.host._stream._listeners)
    path = f"/notebooks/{nid}/runtime"
    existing = await finished(
        harness.app, "PUT", path, headers=key("existing")
    )
    assert existing.status == 200
    assert harness.host._stream._listeners == listeners
    rejected = await finished(
        harness.app, "PUT", path, headers=key("invalid"), body=b"{"
    )
    assert rejected.status == 400
    assert context.mutations.remembered("invalid") is None
    assert harness.host._stream._listeners == listeners
    harness.now = 30
    assert context.mutations.remembered("existing") is None


async def test_run_filter_over_http(harness: Harness) -> None:
    nid = await harness.running()
    notebook = await harness.host.notebook(nid)
    first = notebook.run("1", request_id="first", request=None).unwrap()
    notebook.observe(
        be.Planned(
            first.id,
            (be.PlannedExecution(protocol.ExecutionId("e1"), None, "h"),),
        )
    )
    notebook.observe(
        be.Completed(protocol.ExecutionId("e1"), protocol.SucceededOutcome())
    )
    notebook.observe(be.Done(first.id, "succeeded"))
    notebook.run("2", request_id="second", request=None).unwrap()
    response, task, disconnect = request(
        harness.app,
        "GET",
        f"/notebooks/{nid}/events",
        headers=AUTH,
        query=f"run_id={first.id}&kinds=run",
    )
    try:
        await wait_for(response, until_ready)
        assert response.names() == ["run", "ready"]
        assert response.records[0]["data"]["run"]["id"] == first.id
    finally:
        disconnect()
        await asyncio.wait_for(task, 5)
    invalid = await finished(
        harness.app,
        "GET",
        f"/notebooks/{nid}/events",
        headers=AUTH,
        query="run_id=",
    )
    assert invalid.status == 400


async def test_interrupting_an_unstarted_run_after_shutdown(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    nid = await harness.running()
    runs = f"/notebooks/{nid}/runtime/runs"
    execute = f"/notebooks/{nid}/runtime/execute"
    accepted = await finished(
        harness.app,
        "POST",
        execute,
        headers=key("queued"),
        body=b'{"code":"1"}',
    )
    assert accepted.status == 202
    run_id = accepted.json()["id"]
    notebook = await harness.host.notebook(nid)
    runtime_id = runtime_id_of(notebook)
    notebook.stop().unwrap()
    notebook.observe(be.Exited(runtime_id))

    def snapshot_unavailable(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("run lookup must not build a snapshot")

    monkeypatch.setattr(harness.host, "events", snapshot_unavailable)
    completed = await finished(
        harness.app, "DELETE", f"{runs}/{run_id}", headers=key("completed")
    )
    assert completed.status == 409
    unknown = await finished(
        harness.app, "DELETE", f"{runs}/unknown", headers=key("unknown")
    )
    assert unknown.status == 404
    harness.now = 61
    harness.host.expire()
    expired = await finished(
        harness.app, "DELETE", f"{runs}/{run_id}", headers=key("expired")
    )
    assert expired.status == 404


@pytest.mark.parametrize("allowed", ["runtime.run", "runtime.execute"])
@pytest.mark.parametrize("scope", ["notebook", "host"])
async def test_execution_permissions_are_independent(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, allowed: str, scope: str
) -> None:
    nid = await harness.running()
    notebook = await harness.host.notebook(nid)
    (cell,) = notebook.document
    if scope == "notebook":
        harness.host.update_notebook(
            msgspec.structs.replace(
                harness.host.notebooks[nid], operations=(allowed,)
            )
        )
    else:
        monkeypatch.setattr(
            harness.host, "_host", protocol.Host(operations=(allowed,))
        )
    for operation, path, body in [
        ("runtime.run", "/runtime/runs", {"cells": [{"id": cell.id}]}),
        ("runtime.execute", "/runtime/execute", {"code": "1"}),
        ("notebook.edit", "/edits", {"changes": []}),
    ]:
        calls_before = len(harness.backend().calls)
        response = await finished(
            harness.app,
            "POST",
            f"/notebooks/{nid}{path}",
            headers=key(operation),
            body=msgspec.json.encode(body),
        )
        if operation == allowed:
            assert response.status == 202, response.body
            interrupted = await finished(
                harness.app,
                "DELETE",
                f"/notebooks/{nid}/runtime/runs/{response.json()['id']}",
                headers=key("cancel"),
            )
            assert interrupted.status == 202, interrupted.body
            interrupted = await finished(
                harness.app,
                "POST",
                f"/notebooks/{nid}/runtime/interrupt",
                headers=key("interrupt"),
            )
            assert interrupted.status == 202, interrupted.body
        else:
            assert response.status == (403 if scope == "notebook" else 501), (
                response.body
            )
            assert len(harness.backend().calls) == calls_before


async def test_breakpoints_can_be_set_before_starting_a_runtime(
    harness: Harness,
) -> None:
    response = await finished(
        harness.app,
        "PUT",
        f"/extensions/marimo.breakpoints/notebooks/{harness.notebook_id}",
        headers=key("set"),
        body=b'{"cells":{"a":[3,1,3]}}',
    )
    assert response.status == 200
    assert response.json() == {"cells": {"a": [1, 3]}}


async def test_runtime_interrupt_over_http(harness: Harness) -> None:
    app, nid = harness.app, harness.notebook_id
    interrupt = f"/notebooks/{nid}/runtime/interrupt"

    refused = await finished(app, "POST", interrupt, headers=key("i0"))
    assert refused.status == 409
    assert refused.json()["type"].endswith(":no-runtime")

    await harness.running()
    notebook = await harness.host.notebook(nid)
    accepted = await finished(app, "POST", interrupt, headers=key("i1"))
    assert accepted.status == 202
    assert accepted.json()["id"] == runtime_id_of(notebook)
    assert accepted.json()["state"]["status"] == "ready"
    assert harness.backend().calls[-1] == ("interrupt",)

    # A retry answers with the first acknowledgement and interrupts nothing.
    repeated = await finished(app, "POST", interrupt, headers=key("i1"))
    assert (repeated.status, repeated.body) == (202, accepted.body)
    assert harness.backend().calls.count(("interrupt",)) == 1


async def test_scratch_runs_over_http(harness: Harness) -> None:
    app, nid = harness.app, harness.notebook_id
    runs = f"/notebooks/{nid}/runtime/runs"
    execute = f"/notebooks/{nid}/runtime/execute"
    body = json.dumps({"code": "3 * 3"}).encode()

    refused = await finished(
        app, "POST", execute, headers=key("r0"), body=body
    )
    assert refused.status == 409
    assert refused.json()["type"].endswith(":no-runtime")

    await harness.running()
    accepted = await finished(
        app, "POST", execute, headers=key("r1"), body=body
    )
    assert accepted.status == 202
    run_id = accepted.json()["id"]
    assert accepted.json()["state"] == {"status": "queued"}
    assert harness.backend().calls[-1] == ("run", run_id, "3 * 3")

    repeated = await finished(
        app, "POST", execute, headers=key("r1"), body=body
    )
    assert repeated.status == 202
    assert repeated.body == accepted.body
    assert harness.backend().calls.count(("run", run_id, "3 * 3")) == 1
    notebook = await harness.host.notebook(nid)
    notebook.observe(
        be.Planned(run_id, (be.PlannedExecution("e1", None, "hash"),))
    )
    notebook.observe(be.Started("e1"))
    running = await finished(
        app, "POST", execute, headers=key("r1"), body=body
    )
    assert running.json()["state"]["status"] == "running"
    reused = await finished(
        app,
        "POST",
        execute,
        headers=key("r1"),
        body=json.dumps({"code": "4"}).encode(),
    )
    assert reused.status == 409

    queued = await finished(app, "POST", execute, headers=key("r2"), body=body)
    assert queued.status == 202
    assert queued.json()["state"] == {"status": "queued"}
    assert queued.json()["id"] != run_id
    assert harness.backend().calls[-1] == ("run", queued.json()["id"], "3 * 3")

    interrupted = await finished(
        app, "DELETE", f"{runs}/{run_id}", headers=key("i1")
    )
    assert interrupted.status == 202
    assert harness.backend().calls[-1] == ("cancel", run_id)

    notebook.observe(be.Completed("e1", protocol.CancelledOutcome()))
    notebook.observe(be.Done(run_id, "cancelled"))
    completed = await finished(
        app, "POST", execute, headers=key("r1"), body=body
    )
    state = completed.json()["state"]
    assert (state["status"], state["outcome"]["kind"]) == (
        "completed",
        "cancelled",
    )
    assert state["completed_at"] is not None
    late = await finished(app, "DELETE", f"{runs}/{run_id}", headers=key("i2"))
    assert late.status == 409
    missing = await finished(app, "DELETE", runs + "/zz", headers=key("i3"))
    assert missing.status == 404

    invalid = await finished(
        app, "POST", execute, headers=key("r3"), body=b"{}"
    )
    assert invalid.status == 400
    malformed = await finished(
        app, "POST", execute, headers=key("r4"), body=b"{"
    )
    assert malformed.status == 400
    assert malformed.json()["type"].endswith(":invalid-request")
    unkeyed = await finished(app, "POST", execute, headers=AUTH, body=body)
    assert unkeyed.status == 400


@pytest.mark.parametrize("editor_auth", [False, True])
@pytest.mark.parametrize("cell_run", [False, True])
async def test_a_run_hands_its_request_to_the_backend(
    harness: Harness,
    editor_auth: bool,
    cell_run: bool,
) -> None:
    nid = await harness.running()
    path = f"/notebooks/{nid}/runtime/" + ("runs" if cell_run else "execute")
    headers = {**key("run"), "X-Trace": "abc", "Cookie": "session=s"}
    query = "debug=1"
    if editor_auth:
        headers.update(
            {
                "Authorization": "Bearer application-token",
                "Marimo-Server-Token": "skew-id-1",
            }
        )
        query += (
            f"&access_token={harness.app.state.session_manager.auth_token}"
        )
    notebook = await harness.host.notebook(nid)
    body = (
        msgspec.json.encode(
            {"cells": [{"id": cell.id} for cell in notebook.document]}
        )
        if cell_run
        else b'{"code":"1"}'
    )
    accepted = await finished(
        harness.app,
        "POST",
        path,
        headers=headers,
        body=body,
        query=query,
    )
    assert accepted.status == 202
    [submitted] = harness.backend().requests
    assert submitted is not None
    # The editor serves the host routes below its own prefix.
    assert submitted.url["path"].endswith(path)
    assert submitted.url["query"] == query
    assert submitted.headers["x-trace"] == "abc"
    if editor_auth:
        assert submitted.headers["authorization"] == "Bearer application-token"
    else:
        assert "authorization" not in submitted.headers
    assert submitted.query_params == parse_qs(query)
    assert submitted.path_params == {"notebook_id": nid}
    assert submitted.cookies == {"session": "s"}


@pytest.mark.parametrize(
    "harness",
    [RetentionPolicy(ephemeral_seconds=10)],
    indirect=True,
)
@pytest.mark.parametrize("cell_id", [None, "a"])
async def test_request_receipts_expire_independently_of_results(
    harness: Harness, cell_id: str | None
) -> None:
    nid = await harness.running()
    notebook = await harness.host.notebook(nid)
    execute = f"/notebooks/{nid}/runtime/execute"
    body = b'{"code":"42"}'
    accepted = await finished(
        harness.app, "POST", execute, headers=key("run"), body=body
    )
    run_id = protocol.RunId(accepted.json()["id"])
    eid = protocol.ExecutionId("execution")
    notebook.observe(
        be.Planned(run_id, (be.PlannedExecution(eid, cell_id, "hash"),))
    )
    notebook.observe(be.Started(eid))
    harness.now = 100
    active = await finished(
        harness.app, "POST", execute, headers=key("run"), body=body
    )
    assert active.json()["id"] == run_id
    assert active.json()["state"]["status"] == "running"
    notebook.observe(be.Completed(eid, protocol.SucceededOutcome()))
    notebook.observe(be.Done(run_id, "succeeded"))
    harness.now = 129
    harness.host.expire()
    replayed = await finished(
        harness.app, "POST", execute, headers=key("run"), body=body
    )
    assert replayed.json()["id"] == run_id
    assert replayed.json()["state"]["status"] == "completed"
    assert replayed.json()["state"]["outcome"]["kind"] == "succeeded"
    assert any(
        isinstance(
            event.event,
            (protocol.ExecutionEvent, protocol.ExecutionRemovedEvent),
        )
        for event in harness.host.events(notebook_id=nid)
    ) == (cell_id is not None)
    conflicting = await finished(
        harness.app, "POST", execute, headers=key("run"), body=b'{"code":"43"}'
    )
    assert conflicting.status == 409

    harness.now = 130
    fresh = await finished(
        harness.app, "POST", execute, headers=key("run"), body=b'{"code":"43"}'
    )
    assert fresh.status == 202
    assert fresh.json()["id"] != run_id
    assert [call for call in harness.backend().calls if call[0] == "run"] == [
        ("run", run_id, "42"),
        ("run", fresh.json()["id"], "43"),
    ]


@pytest.mark.parametrize("cancel_waiter", [False, True])
async def test_concurrent_retries_share_the_mutation(
    harness: Harness, monkeypatch: pytest.MonkeyPatch, cancel_waiter: bool
) -> None:
    started, release = asyncio.Event(), asyncio.Event()
    create = harness.bridge.create

    async def delayed_create(
        target: Path, *, name: str | None, request_id: str
    ) -> protocol.Notebook:
        started.set()
        await release.wait()
        return await create(target, name=name, request_id=request_id)

    monkeypatch.setattr(harness.bridge, "create", delayed_create)
    body = json.dumps(
        {"project_id": harness.bridge.index.project_id, "path": "new.py"}
    ).encode()
    first, first_task, _ = request(
        harness.app, "POST", "/notebooks", headers=key("create"), body=body
    )
    await asyncio.wait_for(started.wait(), 5)
    try:
        conflicting = await finished(
            harness.app,
            "POST",
            "/notebooks",
            headers=key("create"),
            body=json.dumps(
                {
                    "project_id": harness.bridge.index.project_id,
                    "path": "other.py",
                }
            ).encode(),
        )
        assert conflicting.status == 409
        if cancel_waiter:
            first_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first_task
        retry, retry_task, _ = request(
            harness.app, "POST", "/notebooks", headers=key("create"), body=body
        )
        # Queue the release after the retry has entered the request handler.
        asyncio.get_running_loop().call_soon(release.set)
        await asyncio.wait_for(retry_task, 5)
        assert retry.status == 201
        if not cancel_waiter:
            await asyncio.wait_for(first_task, 5)
            assert first.body == retry.body
        assert (harness.root / "new.py").exists()
        assert not (harness.root / "other.py").exists()
        assert sorted(n.path for n in harness.host.notebooks.values()) == [
            "forecasts.py",
            "new.py",
        ]
    finally:
        release.set()
        await asyncio.gather(first_task, return_exceptions=True)


async def test_rejected_mutations_do_not_reserve_the_key(
    harness: Harness,
) -> None:
    path = f"/notebooks/{harness.notebook_id}"
    rejected = await finished(
        harness.app,
        "PATCH",
        path,
        headers=key("move"),
        body=b'{"path":"forecasts.py"}',
    )
    assert rejected.status == 409
    corrected = await finished(
        harness.app,
        "PATCH",
        path,
        headers=key("move"),
        body=b'{"path":"corrected.py"}',
    )
    assert corrected.status == 200
    assert corrected.json()["path"] == "corrected.py"
    assert (harness.root / "corrected.py").exists()
    assert not (harness.root / "forecasts.py").exists()


async def test_create_update_and_delete_notebooks(harness: Harness) -> None:
    app, root = harness.app, harness.root
    project = harness.bridge.index.project_id

    created = await finished(
        app,
        "POST",
        "/notebooks",
        headers=key("c1"),
        body=json.dumps(
            {"project_id": project, "path": "new/one.py"}
        ).encode(),
    )
    assert created.status == 201, created.body
    record = created.json()
    assert record["path"] == str(Path("new") / "one.py")
    assert record["name"] == "one"
    assert (root / "new" / "one.py").read_text().startswith("import marimo")
    assert record["id"] in harness.host.notebooks

    again = await finished(
        app,
        "POST",
        "/notebooks",
        headers=key("c2"),
        body=json.dumps(
            {"project_id": project, "path": "new/one.py"}
        ).encode(),
    )
    assert again.status == 409
    escaped = await finished(
        app,
        "POST",
        "/notebooks",
        headers=key("c3"),
        body=json.dumps({"project_id": project, "path": "../x.py"}).encode(),
    )
    assert escaped.status == 400
    elsewhere = await finished(
        app,
        "POST",
        "/notebooks",
        headers=key("c4"),
        body=json.dumps({"project_id": "nope", "path": "y.py"}).encode(),
    )
    assert elsewhere.status == 404

    moved = await finished(
        app,
        "PATCH",
        f"/notebooks/{record['id']}",
        headers=key("u1"),
        body=json.dumps({"path": "two.py", "name": "Two"}).encode(),
    )
    assert moved.status == 200, moved.body
    assert moved.json()["path"] == "two.py"
    assert moved.json()["name"] == "Two"
    assert (root / "two.py").exists()
    assert not (root / "new" / "one.py").exists()
    harness.bridge.index.refresh()
    assert harness.host.notebooks[record["id"]].name == "Two"

    onto = await finished(
        app,
        "PATCH",
        f"/notebooks/{record['id']}",
        headers=key("u2"),
        body=json.dumps({"path": "forecasts.py"}).encode(),
    )
    assert onto.status == 409

    deleted = await finished(
        app, "DELETE", f"/notebooks/{record['id']}", headers=key("d1")
    )
    assert deleted.status == 204
    assert not (root / "two.py").exists()
    assert record["id"] not in harness.host.notebooks

    repeated = await finished(
        app, "DELETE", f"/notebooks/{record['id']}", headers=key("d1")
    )
    assert repeated.status == 204
    assert repeated.body == deleted.body == b""

    invalid = await finished(
        app,
        "DELETE",
        f"/notebooks/{record['id']}",
        headers=key("d1"),
        body=b'{"extra": true}',
    )
    assert invalid.status == 400
    assert invalid.json()["type"].endswith(":invalid-request")

    await harness.running()
    busy = await finished(
        app, "DELETE", f"/notebooks/{harness.notebook_id}", headers=key("d2")
    )
    assert busy.status == 409


async def test_open_selects_the_notebook_outside_the_working_directory(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = harness.root / "forecasts.py"
    workspace = SingleFileWorkspace(MarimoFile(name=file.name, path=str(file)))
    harness.app.state.session_manager.workspace = workspace
    launch = harness.root / "launch"
    launch.mkdir()
    (launch / file.name).write_text("another notebook")
    monkeypatch.chdir(launch)
    opened: list[str] = []
    ready = threading.Event()

    def open_browser(_browser: str, url: str) -> None:
        opened.append(url)
        ready.set()

    monkeypatch.setattr(notebook_api, "open_url_in_browser", open_browser)
    response = await finished(
        harness.app,
        "POST",
        f"/notebooks/{harness.notebook_id}/open",
        headers=key("o1"),
    )

    assert response.status == 200
    url = response.json()["url"]
    query = parse_qs(urlsplit(url).query)
    assert workspace.resolve(query["file"][0]) == str(file)
    assert query["access_token"] == ["fake-token"]
    assert TOKEN not in url
    assert await asyncio.to_thread(ready.wait, 5)
    assert opened == [url]


async def test_operations_the_host_does_not_offer_are_501(
    harness: Harness,
) -> None:
    notebook = await harness.host.notebook(harness.notebook_id)
    host = Host(operations=[])
    [project] = [
        e.event.data.project
        for e in harness.host.events()
        if isinstance(e.event.data, ProjectMessage)
    ]
    host.update_project(project)
    host.add_notebook(harness.host.notebooks[notebook.id], make_notebook)
    harness.bridge.host = host
    harness.app.state.host_context = HostContext(
        bridge=harness.bridge, token=TOKEN, port=PORT
    )
    response = await finished(
        harness.app,
        "PUT",
        f"/notebooks/{notebook.id}/runtime",
        headers=key("x1"),
    )
    assert response.status == 501
    assert response.json()["type"].endswith(":unsupported-operation")


async def test_competing_moves_preserve_both_notebooks(
    harness: Harness,
) -> None:
    first = harness.root / "forecasts.py"
    second = harness.root / "second.py"
    first.write_text("first notebook")
    second.write_text("second notebook")
    other = harness.bridge.index.ensure(str(second))
    assert other is not None
    ids = [harness.notebook_id, other.id]

    responses = await asyncio.gather(
        *(
            finished(
                harness.app,
                "PATCH",
                f"/notebooks/{nid}",
                headers=key(f"move-{i}"),
                body=b'{"path":"destination.py"}',
            )
            for i, nid in enumerate(ids)
        )
    )

    assert sorted(r.status for r in responses) == [200, 409]
    records = [harness.host.notebooks[nid] for nid in ids]
    assert len({record.path for record in records}) == 2
    assert {
        (harness.root / record.path).read_text()
        for record in records
        if record.path is not None
    } == {"first notebook", "second notebook"}


@pytest.mark.parametrize("operation", ["create", "move"])
async def test_symlink_escape_has_no_filesystem_side_effects(
    harness: Harness, tmp_path: Path, operation: str
) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (harness.root / "link").symlink_to(outside, target_is_directory=True)
    source = harness.root / "forecasts.py"
    original = source.read_text()
    if operation == "create":
        response = await finished(
            harness.app,
            "POST",
            "/notebooks",
            headers=key("escape"),
            body=json.dumps(
                {
                    "project_id": harness.bridge.index.project_id,
                    "path": "link/nested/new.py",
                }
            ).encode(),
        )
    else:
        response = await finished(
            harness.app,
            "PATCH",
            f"/notebooks/{harness.notebook_id}",
            headers=key("escape"),
            body=b'{"path":"link/nested/new.py"}',
        )
    assert response.status == 409
    assert list(outside.iterdir()) == []
    assert source.read_text() == original
    assert [n.path for n in harness.host.notebooks.values()] == [
        "forecasts.py"
    ]


NOTEBOOK = """import marimo

__generated_with = "0.0.0"
app = marimo.App(width="full")


@app.cell
def _():
    x = 21
    return (x,)


@app.cell(hide_code=True)
def _(x):
    y = x * 2
    return


if __name__ == "__main__":
    app.run()
"""


@pytest.mark.parametrize("preanalyzed", [False, True])
async def test_the_notebook_stream_carries_cells_then_the_document(
    harness: Harness,
    preanalyzed: bool,
) -> None:
    (harness.root / "forecasts.py").write_text(NOTEBOOK)
    if preanalyzed:
        await analyzed(await harness.host.notebook(harness.notebook_id))
    response, _, disconnect = request(
        harness.app,
        "GET",
        f"/notebooks/{harness.notebook_id}/events",
        headers=AUTH,
    )
    await wait_for(
        response, lambda r: until_ready(r) and "analysis" in r.names()
    )
    disconnect()

    # Analysis follows the document, but can finish before or after ready.
    names = response.names()
    assert [name for name in names if name != "analysis"] == [
        "notebook",
        "cell",
        "cell",
        "document",
        "attachment",
        "marimo.breakpoints",
        "marimo.configuration",
        "ready",
    ]
    assert names.count("analysis") == 1
    assert names.index("analysis") > names.index("document")
    first, second = (r["data"]["cell"] for r in response.records[1:3])
    document = response.records[3]["data"]["document"]
    analysis = response.records[names.index("analysis")]["data"]["analysis"]
    assert first["code"] == "x = 21"
    assert second["code"] == "y = x * 2"
    assert second["config"]["hide_code"] is True
    assert document["order"] == [first["id"], second["id"]]
    assert document["app_config"] == {"width": "full"}
    assert "policy" not in document
    assert document["saved_etag"] == document["etag"]
    assert all(
        c["notebook_id"] == harness.notebook_id for c in (first, second)
    )
    assert analysis["notebook_id"] == harness.notebook_id
    assert analysis["document_etag"] == document["etag"]
    assert analysis["cells"] == {
        first["id"]: {
            "defs": ["x"],
            "refs": [],
            "diagnostics": [],
            "parents": [],
        },
        second["id"]: {
            "defs": ["y"],
            "refs": ["x"],
            "diagnostics": [],
            "parents": [first["id"]],
        },
    }

    # A filtered stream is a snapshot of the document alone, and a second
    # connection reuses the loaded document.
    response, _, disconnect = request(
        harness.app,
        "GET",
        f"/notebooks/{harness.notebook_id}/events",
        headers=AUTH,
        query="kinds=cell,document",
    )
    await wait_for(response, until_ready)
    disconnect()
    assert response.names() == ["cell", "cell", "document", "ready"]
    assert response.records[2]["data"]["document"] == document


async def test_an_unreadable_notebook_stays_in_the_catalog_and_can_retry(
    harness: Harness,
) -> None:
    file = harness.root / "forecasts.py"
    file.write_text("print('not a notebook')\n")
    notebook_id = harness.notebook_id

    response = await finished(
        harness.app,
        "GET",
        f"/notebooks/{notebook_id}/events",
        headers=AUTH,
    )
    assert response.status == 409
    assert harness.host.peek_notebook(notebook_id) is None
    assert notebook_id in harness.host.notebooks
    assert harness.backends == {}

    file.write_text(NOTEBOOK)
    notebook = await harness.host.notebook(notebook_id)
    assert [cell.code for cell in notebook.document] == [
        "x = 21",
        "y = x * 2",
    ]


async def test_deleting_an_unreadable_notebook_does_not_initialize_it(
    harness: Harness,
) -> None:
    file = harness.root / "forecasts.py"
    file.write_text("print('not a notebook')\n")
    notebook_id = harness.notebook_id
    response = await finished(
        harness.app,
        "DELETE",
        f"/notebooks/{notebook_id}",
        headers=key("delete-unreadable"),
    )
    assert response.status == 204
    assert notebook_id not in harness.host.notebooks
    assert not file.exists()
    assert harness.backends == {}


def edit_body(*changes: dict[str, object]) -> bytes:
    return json.dumps({"changes": list(changes)}).encode()


async def opened(harness: Harness) -> tuple[Response, Callable[[], None]]:
    """Open the notebook's stream past `ready`, returning it and its closer."""
    (harness.root / "forecasts.py").write_text(NOTEBOOK)
    response, _, disconnect = request(
        harness.app,
        "GET",
        f"/notebooks/{harness.notebook_id}/events",
        headers=AUTH,
    )
    await wait_for(response, until_ready)
    return response, disconnect


def first_record(stream: Response, event: str) -> dict[str, Any]:
    return next(r["data"] for r in stream.records if r.get("event") == event)


async def test_an_edit_reaches_the_stream_as_one_unit(
    harness: Harness,
) -> None:
    stream, disconnect = await opened(harness)
    document = first_record(stream, "document")["document"]
    # The first revision's analysis arrives off the event loop.
    await wait_for(stream, lambda r: "analysis" in r.names())
    seen = len(stream.records)

    edited = await finished(
        harness.app,
        "POST",
        f"/notebooks/{harness.notebook_id}/edits",
        headers=key("edit-1"),
        body=edit_body(
            {
                "kind": "create_cell",
                "cell": {"id": "fresh", "code": "z = 3"},
            }
        ),
    )
    assert edited.status == 200, edited.body
    response = edited.json()
    assert set(response["cells"]) == {"fresh"}
    assert response["document"]["order"] == [*document["order"], "fresh"]
    assert response["document"]["saved_etag"] == document["etag"]
    assert response["document"]["etag"] != document["etag"]

    await wait_for(stream, lambda r: r.names().count("analysis") >= 2)
    after = [r for r in stream.records[seen:] if "event" in r]
    assert [r["event"] for r in after] == ["cell", "document", "analysis"]
    assert all(r["data"]["request_id"] == "edit-1" for r in after)
    assert (
        after[0]["data"]["cell"]["etag"] == response["cells"]["fresh"]["etag"]
    )
    assert after[1]["data"]["document"] == response["document"]
    analysis = after[2]["data"]["analysis"]
    assert analysis["document_etag"] == response["document"]["etag"]
    assert analysis["cells"]["fresh"]["defs"] == ["z"]
    assert "z = 3" not in (harness.root / "forecasts.py").read_text()
    disconnect()


async def test_a_stale_etag_fails_the_precondition_and_changes_nothing(
    harness: Harness,
) -> None:
    stream, disconnect = await opened(harness)
    disconnect()
    cell = first_record(stream, "cell")["cell"]
    document = first_record(stream, "document")["document"]

    refused = await finished(
        harness.app,
        "POST",
        f"/notebooks/{harness.notebook_id}/edits",
        headers=key("edit-stale"),
        body=edit_body(
            {
                "kind": "create_cell",
                "cell": {"id": "new", "code": "1"},
            },
            {
                "kind": "replace_cell",
                "base_etag": "0000000000000000",
                "cell": {"id": cell["id"], "code": "x = 99"},
            },
        ),
    )
    assert refused.status == 412
    problem = refused.json()
    assert problem["type"].endswith(":precondition-failed")
    assert problem["index"] == 1
    assert problem["cell"]["etag"] == cell["etag"]
    assert problem["document"]["etag"] == document["etag"]

    invalid = await finished(
        harness.app,
        "POST",
        f"/notebooks/{harness.notebook_id}/edits",
        headers=key("edit-invalid"),
        body=edit_body(
            {"kind": "set_order", "base_etag": "*", "order": [cell["id"]]},
        ),
    )
    assert invalid.status == 400
    assert invalid.json()["type"].endswith(":invalid-request")

    again, disconnect = await opened(harness)
    disconnect()
    assert (
        first_record(again, "document")["document"]["etag"] == document["etag"]
    )


async def test_save_writes_the_file_and_reports_the_saved_revision(
    harness: Harness,
) -> None:
    stream, disconnect = await opened(harness)
    edited = await finished(
        harness.app,
        "POST",
        f"/notebooks/{harness.notebook_id}/edits",
        headers=key("edit-1"),
        body=edit_body(
            {
                "kind": "create_cell",
                "cell": {"id": "fresh", "code": "z = 3"},
            }
        ),
    )
    assert edited.status == 200, edited.body
    etag = edited.json()["document"]["etag"]
    assert "z = 3" not in (harness.root / "forecasts.py").read_text()

    # A weak validator never matches, even one naming the current etag.
    for header in ('"stale"', "W/stale, other", f'W/"{etag}"'):
        stale = await finished(
            harness.app,
            "POST",
            f"/notebooks/{harness.notebook_id}/save",
            headers={**key(f"save-{header}"), "If-Match": header},
            body=b"{}",
        )
        assert stale.status == 412, stale.body
        assert stale.json()["type"].endswith(":precondition-failed")
        assert stale.json()["index"] == 0
        assert stale.json()["document"]["etag"] == etag

    saved = await finished(
        harness.app,
        "POST",
        f"/notebooks/{harness.notebook_id}/save",
        headers={**key("save-1"), "If-Match": f'W/"other", "{etag}"'},
        body=b"{}",
    )
    assert saved.status == 200, saved.body
    assert saved.json()["document"]["saved_etag"] == etag
    text = (harness.root / "forecasts.py").read_text()
    assert "z = 3" in text
    assert 'width="full"' in text
    await wait_for(
        stream,
        lambda r: any(
            x.get("event") == "document"
            and x["data"]["document"]["saved_etag"] == etag
            and x["data"]["request_id"] == "save-1"
            for x in r.records
        ),
    )

    # A retry under the same key with another precondition is another request.
    again = await finished(
        harness.app,
        "POST",
        f"/notebooks/{harness.notebook_id}/save",
        headers={**key("save-1"), "If-Match": '"stale"'},
        body=b"{}",
    )
    assert again.status == 409
    assert "another request" in again.json()["detail"]
    disconnect()


async def test_edits_during_a_save_remain_unsaved(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    notebook = await harness.host.notebook(harness.notebook_id)
    document = notebook.document
    written = document.etag
    started = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original = AppFileManager.save_from_cells

    def save(self: AppFileManager, cells: Any, **kwargs: Any) -> str:
        loop.call_soon_threadsafe(started.set)
        assert release.wait(5)
        return original(self, cells, **kwargs)

    monkeypatch.setattr(AppFileManager, "save_from_cells", save)
    saved, task, _ = request(
        harness.app,
        "POST",
        f"/notebooks/{harness.notebook_id}/save",
        headers=key("save-before-edit"),
        body=b"{}",
    )
    try:
        await asyncio.wait_for(started.wait(), 5)
        edited = await finished(
            harness.app,
            "POST",
            f"/notebooks/{harness.notebook_id}/edits",
            headers=key("edit-during-save"),
            body=edit_body(
                {
                    "kind": "create_cell",
                    "cell": {"id": "new", "code": "new_value = 42"},
                }
            ),
        )
        assert edited.status == 200, edited.body
    finally:
        release.set()
        await asyncio.wait_for(task, 5)

    assert saved.status == 200, saved.body
    assert saved.json()["document"] == {
        **edited.json()["document"],
        "saved_etag": written,
    }
    assert "new_value" not in (harness.root / "forecasts.py").read_text()


async def test_a_file_changed_outside_marimo_needs_a_decision(
    harness: Harness,
) -> None:
    stream, disconnect = await opened(harness)
    disconnect()
    cell = first_record(stream, "cell")["cell"]
    file = harness.root / "forecasts.py"
    edited = await finished(
        harness.app,
        "POST",
        f"/notebooks/{harness.notebook_id}/edits",
        headers=key("edit-1"),
        body=edit_body(
            {
                "kind": "replace_cell",
                "base_etag": cell["etag"],
                "cell": {"id": cell["id"], "code": "x = 99"},
            }
        ),
    )
    assert edited.status == 200, edited.body
    file.write_text(file.read_text().replace("x = 21", "x = 22"))

    async def save(name: str, body: bytes) -> Response:
        return await finished(
            harness.app,
            "POST",
            f"/notebooks/{harness.notebook_id}/save",
            headers=key(name),
            body=body,
        )

    asked = await save("save-1", b"{}")
    assert asked.status == 409, asked.body
    problem = asked.json()
    assert problem["type"].endswith(":decision-required")
    assert [d["id"] for d in problem["decisions"]] == ["file"]
    assert [o["id"] for o in problem["decisions"][0]["options"]] == [
        "overwrite",
        "reload",
    ]
    assert "x = 22" in file.read_text()

    unknown = await save("save-2", b'{"decisions": {"file": "merge"}}')
    assert unknown.status == 400, unknown.body
    assert unknown.json()["type"].endswith(":invalid-request")

    reloaded = await save("save-3", b'{"decisions": {"file": "reload"}}')
    assert reloaded.status == 200, reloaded.body
    response = reloaded.json()
    assert response["document"]["saved_etag"] == response["document"]["etag"]
    assert set(response["cells"]) == {cell["id"]}
    document = (await harness.host.notebook(harness.notebook_id)).document
    assert document.cell(cell["id"]).code == "x = 22"  # type: ignore[union-attr]
    assert "x = 22" in file.read_text()

    # With the document back in step with the file, a plain save proceeds.
    edited = await finished(
        harness.app,
        "POST",
        f"/notebooks/{harness.notebook_id}/edits",
        headers=key("edit-2"),
        body=edit_body(
            {
                "kind": "replace_cell",
                "base_etag": "*",
                "cell": {"id": cell["id"], "code": "x = 100"},
            }
        ),
    )
    assert edited.status == 200, edited.body
    file.write_text(file.read_text().replace("x = 22", "x = 23"))
    overwritten = await save("save-4", b'{"decisions": {"file": "overwrite"}}')
    assert overwritten.status == 200, overwritten.body
    assert "x = 100" in file.read_text()
    assert (await save("save-5", b"{}")).status == 200

    # The host's own writes are not changes, even when the file does not
    # read back as written: a new cell's id is not stored in the file.
    for n, change, code in (
        (6, {"kind": "create_cell"}, "y = 1\n\n"),
        (7, {"kind": "replace_cell", "base_etag": "*"}, "y = 2"),
    ):
        edited = await finished(
            harness.app,
            "POST",
            f"/notebooks/{harness.notebook_id}/edits",
            headers=key(f"edit-{n}"),
            body=edit_body(
                {
                    **change,
                    "cell": {"id": "fresh", "code": code},
                }
            ),
        )
        assert edited.status == 200, edited.body
        assert (await save(f"save-{n}", b"{}")).status == 200


@pytest.mark.parametrize("query", ["", "kinds=marimo"])
async def test_marimo_notifications_use_their_own_sse_kind(
    harness: Harness, query: str
) -> None:
    notebook = await harness.host.notebook(harness.notebook_id)
    response, task, disconnect = request(
        harness.app,
        "GET",
        f"/notebooks/{notebook.id}/events",
        headers=AUTH,
        query=query,
    )
    try:
        await wait_for(response, until_ready)
        payload = MarimoMessage(FocusCellNotification(cell_id="r1"))
        published = notebook.sink.append(
            RoutedEvent(MarimoEvent(payload), notebook_id=notebook.id)
        )
        await wait_for(response, lambda r: "marimo" in r.names())
        assert [r for r in response.records if r.get("event") == "marimo"] == [
            {
                "id": published.event.id,
                "event": "marimo",
                "data": {
                    "marimo": {
                        "op": "focus-cell",
                        "cell_id": "r1",
                    }
                },
            }
        ]
    finally:
        disconnect()
        await asyncio.wait_for(task, 5)


@pytest.mark.parametrize(
    "query", ["", "?kinds=marimo", "?kinds=marimo&run_id=r1"]
)
def test_websocket_delivers_live_events(harness: Harness, query: str) -> None:
    with TestClient(
        with_client_address(harness.app), base_url=f"http://{AUTHORITY}"
    ) as client:
        assert client.portal is not None
        notebook = client.portal.call(
            harness.host.notebook, harness.notebook_id
        )
        client.portal.call(analyzed, notebook)
        payload = MarimoMessage(FocusCellNotification(cell_id="r1"))
        event = RoutedEvent(
            MarimoEvent(payload), notebook_id=notebook.id, run_id="r1"
        )
        client.portal.call(notebook.sink.append, event)
        path = f"{HOST_API_PATH}/notebooks/{notebook.id}/events/ws{query}"
        with client.websocket_connect(
            f"ws://{AUTHORITY}{path}", headers=dict(AUTH)
        ) as websocket:
            initial = socket_snapshot(websocket)
            assert all("id" not in event for event in initial[:-1])
            client.portal.call(
                notebook.sink.append,
                RoutedEvent(
                    MarimoEvent(payload), notebook_id="nb_other", run_id="r1"
                ),
            )
            if "run_id" in query:
                client.portal.call(
                    notebook.sink.append,
                    RoutedEvent(
                        MarimoEvent(payload),
                        notebook_id=notebook.id,
                        run_id="r2",
                    ),
                )
            first = client.portal.call(notebook.sink.append, event)
            client.portal.call(
                notebook.emit, "test.message", {"text": "hello"}
            )
            second = client.portal.call(notebook.sink.append, event)
            expected = {
                "event": "marimo",
                "data": {
                    "marimo": {
                        "op": "focus-cell",
                        "cell_id": "r1",
                    }
                },
            }
            assert websocket.receive_json() == {
                "id": first.event.id,
                **expected,
            }
            if not query:
                custom = websocket.receive_json()
                assert custom["event"] == "custom"
                assert custom["data"]["custom"] == {
                    "type": "test.message",
                    "data": {"text": "hello"},
                }
            assert websocket.receive_json() == {
                "id": second.event.id,
                **expected,
            }


@pytest.mark.parametrize("send_message", [False, True])
def test_websocket_disconnect_detaches_the_client(
    harness: Harness,
    send_message: bool,
) -> None:
    with TestClient(
        with_client_address(harness.app), base_url=f"http://{AUTHORITY}"
    ) as client:
        assert client.portal is not None
        notebook = client.portal.call(
            harness.host.notebook, harness.notebook_id
        )
        client.portal.call(analyzed, notebook)
        removed = asyncio.Event()
        events: list[RoutedEvent] = []

        def observe(event: RoutedEvent) -> None:
            if event.notebook_id == notebook.id and isinstance(
                event.event,
                (protocol.AttachmentEvent, protocol.AttachmentRemovedEvent),
            ):
                events.append(event)
                if isinstance(event.event, protocol.AttachmentRemovedEvent):
                    removed.set()

        unsubscribe = client.portal.call(harness.host.subscribe, observe)
        try:
            path = f"{HOST_API_PATH}/notebooks/{notebook.id}/events/ws"
            with client.websocket_connect(
                f"ws://{AUTHORITY}{path}", headers=dict(AUTH)
            ) as websocket:
                socket_snapshot(websocket)
                if send_message:
                    websocket.send_json({"command": "run"})
                    with pytest.raises(WebSocketDisconnect) as exc:
                        websocket.receive_json()
                    assert exc.value.code == 1003
                else:
                    websocket.close()
                client.portal.call(asyncio.wait_for, removed.wait(), 5)
            assert [event_name(event.event) for event in events] == [
                "attachment",
                "attachment.removed",
            ]
            assert isinstance(events[0].event, protocol.AttachmentEvent)
            assert isinstance(events[1].event, protocol.AttachmentRemovedEvent)
            assert (
                events[1].event.data.id == events[0].event.data.attachment.id
            )
            assert harness.backend().calls == []
        finally:
            client.portal.call(unsubscribe)


@pytest.mark.parametrize(
    ("headers", "address", "authority"),
    [
        ({}, LOOPBACK, AUTHORITY),
        ({"Authorization": "Bearer wrong"}, LOOPBACK, AUTHORITY),
        (AUTH, ("192.0.2.1", 50000), AUTHORITY),
        (AUTH, LOOPBACK, "example.com:1234"),
    ],
)
def test_websocket_rejects_invalid_authentication(
    harness: Harness,
    headers: dict[str, str],
    address: tuple[str, int],
    authority: str,
) -> None:
    client = TestClient(
        with_client_address(harness.app, address),
        base_url=f"http://{authority}",
    )
    path = f"{HOST_API_PATH}/notebooks/{harness.notebook_id}/events/ws"
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(
            f"ws://{authority}{path}", headers=dict(headers)
        ):
            pytest.fail("Unauthenticated socket was accepted")
    assert exc.value.code == 1008
    assert harness.backends == {}


@pytest.mark.parametrize("base_url", ["", "/app"])
@pytest.mark.parametrize("credential", ["cookie", "query"])
@pytest.mark.parametrize(
    ("authority", "address", "rejected_status"),
    [
        (AUTHORITY, LOOPBACK, 401),
        ("notebooks.example:1234", ("192.0.2.1", 50000), 403),
    ],
)
def test_editor_authentication_is_limited_to_notebook_events_and_operations(
    harness: Harness,
    base_url: str,
    credential: str,
    authority: str,
    address: tuple[str, int],
    rejected_status: int,
) -> None:
    app = create_starlette_app(base_url=base_url, enable_auth=True)
    manager = harness.app.state.session_manager
    get_starlette_server_state_init(
        session_manager=manager, base_url=base_url
    ).apply(app.state)
    app.state.host_context = harness.app.state.host_context
    with TestClient(
        with_client_address(app, address), base_url=f"http://{authority}"
    ) as client:
        query = ""
        if credential == "cookie":
            response = client.post(
                f"{base_url}/auth/login",
                data={"password": str(manager.auth_token)},
                follow_redirects=False,
            )
            assert response.status_code == 302
            assert client.cookies
        else:
            query = f"?access_token={manager.auth_token}"
        assert client.portal is not None
        notebook = client.portal.call(
            harness.host.notebook, harness.notebook_id
        )
        path = f"{base_url}{HOST_API_PATH}/notebooks/{notebook.id}"
        separator = "&" if query else "?"
        with client.websocket_connect(
            f"ws://{authority}{path}/events/ws{query}{separator}kinds=marimo"
        ) as websocket:
            socket_snapshot(websocket)
            payload = MarimoMessage(FocusCellNotification(cell_id="r1"))
            published = client.portal.call(
                notebook.sink.append,
                RoutedEvent(MarimoEvent(payload), notebook_id=notebook.id),
            )
            assert websocket.receive_json() == {
                "id": published.event.id,
                "event": "marimo",
                "data": {
                    "marimo": {
                        "op": "focus-cell",
                        "cell_id": "r1",
                    }
                },
            }
        assert harness.backend().calls == []
        edited = client.post(
            f"{path}/edits{query}",
            headers={
                "Idempotency-Key": "editor-1",
                "Marimo-Server-Token": "skew-id-1",
            },
            content=edit_body(
                {
                    "kind": "create_cell",
                    "cell": {"id": "fresh", "code": "z = 3"},
                }
            ),
        )
        assert edited.status_code == 200, edited.text
        assert set(edited.json()["cells"]) == {"fresh"}
        for method, endpoint in (
            ("GET", f"{path}/events"),
            ("PATCH", path),
            ("POST", f"{base_url}{HOST_API_PATH}/notebooks"),
        ):
            response = client.request(
                method, f"{endpoint}{query}", json={"path": "other.py"}
            )
            assert response.status_code == rejected_status
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(
                f"ws://{authority}{base_url}{HOST_API_PATH}/events/ws{query}"
            ):
                pytest.fail("Editor credentials authorized another socket")
        assert exc.value.code == 1008


@pytest.mark.parametrize(
    ("method", "operation"),
    [("POST", "/edits"), ("PUT", "/runtime"), ("DELETE", "/runtime")],
)
@pytest.mark.parametrize(
    ("query", "headers"),
    [
        # A cross-site form cannot send the server token.
        ("?access_token=fake-token", {}),
        ("", {"Marimo-Server-Token": "skew-id-1"}),
    ],
)
def test_editor_operations_need_credentials_and_the_server_token(
    harness: Harness,
    method: str,
    operation: str,
    query: str,
    headers: dict[str, str],
) -> None:
    client = TestClient(
        with_client_address(harness.app, ("192.0.2.1", 50000)),
        base_url="http://notebooks.example:1234",
    )
    path = f"{HOST_API_PATH}/notebooks/{harness.notebook_id}{operation}"
    response = client.request(
        method,
        f"{path}{query}",
        headers={**headers, "Idempotency-Key": "editor-1"},
        content=b"{}",
    )
    assert response.status_code == 401
    assert harness.backends == {}


@pytest.mark.parametrize("base_url", ["", "/app"])
@pytest.mark.parametrize(
    ("method", "operation", "origin", "status"),
    [
        ("POST", "/edits", "http://editor.example", 200),
        ("PUT", "/runtime", "http://editor.example", 200),
        ("DELETE", "/runtime", "http://editor.example", 200),
        ("PUT", "/runtime", "http://other.example", 400),
        ("GET", "/edits", "http://editor.example", 403),
        ("PATCH", "", "http://editor.example", 403),
    ],
)
def test_editor_operation_preflights(
    harness: Harness,
    base_url: str,
    method: str,
    operation: str,
    origin: str,
    status: int,
) -> None:
    app = create_starlette_app(
        base_url=base_url, allow_origins=("http://editor.example",)
    )
    get_starlette_server_state_init(
        session_manager=harness.app.state.session_manager, base_url=base_url
    ).apply(app.state)
    app.state.host_context = harness.app.state.host_context
    with TestClient(
        with_client_address(app, ("192.0.2.1", 50000)),
        base_url="http://notebooks.example:1234",
    ) as client:
        path = f"{base_url}{HOST_API_PATH}/notebooks/{harness.notebook_id}"
        response = client.options(
            f"{path}{operation}",
            headers={
                "Origin": origin,
                "Access-Control-Request-Method": method,
                "Access-Control-Request-Headers": (
                    "content-type,idempotency-key,marimo-server-token"
                ),
            },
        )
    assert (
        response.status_code,
        response.headers.get("access-control-allow-origin"),
    ) == (status, origin if status == 200 else None)
    assert harness.backends == {}


@pytest.mark.parametrize("token", ["wrong", TOKEN])
def test_event_socket_query_requires_the_editor_token(
    harness: Harness, token: str
) -> None:
    client = TestClient(with_client_address(harness.app))
    path = f"{HOST_API_PATH}/notebooks/{harness.notebook_id}/events/ws"
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(
            f"ws://{AUTHORITY}{path}?access_token={token}"
        ):
            pytest.fail("Invalid editor token was accepted")
    assert exc.value.code == 1008
    assert harness.backends == {}


def test_event_socket_respects_disabled_editor_authentication(
    harness: Harness,
) -> None:
    app = create_starlette_app(base_url="", enable_auth=False)
    get_starlette_server_state_init(
        session_manager=harness.app.state.session_manager
    ).apply(app.state)
    app.state.enable_auth = False
    app.state.host_context = harness.app.state.host_context
    with TestClient(
        with_client_address(app), base_url=f"http://{AUTHORITY}"
    ) as client:
        path = f"{HOST_API_PATH}/notebooks/{harness.notebook_id}"
        with client.websocket_connect(f"ws://{AUTHORITY}{path}/events/ws"):
            pass
        assert client.get(path).status_code == 401
        assert harness.backend().calls == []


@pytest.mark.parametrize(
    ("query", "headers", "reason"),
    [
        ("?kinds=bogus", AUTH, "Invalid event kinds"),
        ("?run_id=", AUTH, "run_id must not be empty"),
        ("?cursor=", AUTH, "Invalid event cursor"),
        ("?cursor=1", {**AUTH, "Last-Event-ID": "2"}, "Invalid event cursor"),
        (
            "",
            {**AUTH, "Marimo-Attachment-Identity": ""},
            "Marimo-Attachment-Identity is invalid",
        ),
    ],
)
def test_websocket_rejects_invalid_subscriptions(
    harness: Harness, query: str, headers: dict[str, str], reason: str
) -> None:
    client = TestClient(
        with_client_address(harness.app), base_url=f"http://{AUTHORITY}"
    )
    path = f"{HOST_API_PATH}/notebooks/{harness.notebook_id}/events/ws{query}"
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(
            f"ws://{AUTHORITY}{path}", headers=dict(headers)
        ):
            pytest.fail("Invalid subscription was accepted")
    assert (exc.value.code, exc.value.reason) == (1008, reason)


@pytest.mark.parametrize("path", ["/notebooks/missing/events/ws", "/missing"])
def test_websocket_rejects_unknown_notebooks_and_routes(
    harness: Harness, path: str
) -> None:
    client = TestClient(
        with_client_address(harness.app), base_url=f"http://{AUTHORITY}"
    )
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(
            f"ws://{AUTHORITY}{HOST_API_PATH}{path}", headers=dict(AUTH)
        ):
            pytest.fail("Unknown resource was accepted")
    assert exc.value.code == 1008


def test_websocket_snapshot_failure_releases_subscription(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> list[RoutedEvent]:
        raise RuntimeError("snapshot failed")

    with TestClient(with_client_address(harness.app)) as client:
        assert client.portal is not None
        notebook = client.portal.call(
            harness.host.notebook, harness.notebook_id
        )
        client.portal.call(analyzed, notebook)
        listeners = len(harness.host._stream._listeners)
        monkeypatch.setattr(harness.host, "events", broken)
        url = f"ws://{AUTHORITY}{HOST_API_PATH}/notebooks/{notebook.id}/events/ws"
        with pytest.raises(WebSocketDisconnect) as caught:
            with client.websocket_connect(url, headers=dict(AUTH)):
                pytest.fail("Snapshot failure accepted a connection")
        assert caught.value.code == 1008
        assert notebook._attachments == {}
        assert len(harness.host._stream._listeners) == listeners


async def test_cell_runs_over_http(harness: Harness) -> None:
    nid = await harness.running()
    notebook = await harness.host.notebook(nid)
    (cell,) = notebook.document
    runs = f"/notebooks/{nid}/runtime/runs"

    body = json.dumps({"cells": [{"id": cell.id, "etag": cell.etag}]}).encode()
    accepted = await finished(
        harness.app, "POST", runs, headers=key("r1"), body=body
    )
    assert accepted.status == 202, accepted.body
    run_id = accepted.json()["id"]
    assert harness.backend().calls[-1] == (
        "run_cells",
        run_id,
        notebook.document.etag,
        (cell.id,),
    )

    notebook.observe(be.Done(protocol.RunId(run_id), "succeeded"))
    stale = json.dumps({"cells": [{"id": cell.id, "etag": "0" * 16}]})
    conflict = await finished(
        harness.app, "POST", runs, headers=key("r2"), body=stale.encode()
    )
    assert conflict.status == 412
    assert conflict.json()["type"].endswith(":precondition-failed")
    assert "changed since it was read" in conflict.json()["detail"]
    assert conflict.json()["index"] == 0
    assert conflict.json()["cell"]["etag"] == cell.etag
    assert conflict.json()["document"]["etag"] == notebook.document.etag
    missing = await finished(
        harness.app,
        "POST",
        runs,
        headers=key("missing"),
        body=json.dumps(
            {"cells": [{"id": cell.id}, {"id": "ghost"}]}
        ).encode(),
    )
    assert missing.status == 412
    assert missing.json()["type"].endswith(":precondition-failed")
    assert missing.json()["index"] == 1
    assert missing.json()["cell"] is None
    assert missing.json()["document"]["etag"] == notebook.document.etag

    both = json.dumps({"code": "1", "cells": [{"id": cell.id}]}).encode()
    invalid = await finished(
        harness.app, "POST", runs, headers=key("r3"), body=both
    )
    assert invalid.status == 400


def test_legacy_execution_does_not_start_a_cataloged_notebook(
    harness: Harness,
) -> None:
    with TestClient(
        with_client_address(harness.app), base_url=f"http://{AUTHORITY}"
    ) as client:
        response = client.post(
            "/api/kernel/execute",
            headers={**AUTH, "Marimo-Stable-Session-Id": harness.notebook_id},
            json={"code": "print('do not start')"},
        )
    assert response.status_code == 409
    assert response.json() == {
        "detail": "The notebook has no running session."
    }
    assert harness.backends == {}
    assert "set-cookie" not in response.headers


async def test_configuration_extension_http_errors_and_notebook_context(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = harness.root / "user.toml"
    path.write_text('[display]\ntheme = "light"\n')
    view = (
        await harness.bridge.extensions(harness.notebook_id)
    )._configuration
    assert view is not None
    store = view.manager.user_config_mgr
    monkeypatch.setattr(store, "get_config_path", lambda: str(path))
    store.changed()
    configuration_path = (
        f"/extensions/marimo.configuration/notebooks/{harness.notebook_id}"
    )
    changes = {
        "source_id": "user",
        "changes": [{"path": ["display", "theme"], "value": "dark"}],
    }
    write = key("config-http")
    response = await finished(
        harness.app,
        "PATCH",
        configuration_path,
        headers=write,
        body=json.dumps(changes).encode(),
    )
    assert response.status == 200
    assert response.json()["effective_config"]["display"]["theme"] == "dark"
    retry = await finished(
        harness.app,
        "PATCH",
        configuration_path,
        headers=write,
        body=json.dumps(changes).encode(),
    )
    assert retry.json() == response.json()
    changes["changes"][0]["value"] = "invalid"
    invalid = await finished(
        harness.app,
        "PATCH",
        configuration_path,
        headers=key("invalid-config"),
        body=json.dumps(changes).encode(),
    )
    assert invalid.status == 400
    assert invalid.headers["content-type"] == "application/problem+json"
    assert invalid.json()["type"] == "urn:marimo:problem:invalid-request"
    assert invalid.json()["detail"].startswith("display.theme: ")
    assert path.read_text() == '[display]\ntheme = "dark"\n'
    changes["changes"] = [{"path": ["display", "theme"], "unset": True}]
    response = await finished(
        harness.app,
        "PATCH",
        f"/extensions/marimo.configuration/notebooks/{harness.notebook_id}",
        headers=key("notebook-config"),
        body=json.dumps(changes).encode(),
    )
    assert response.status == 200
    assert response.json()["source_values"]["user"] == {"display": {}}
    assert (
        await harness.host.notebook(harness.notebook_id)
    ).live_runtime is None
    removed = await finished(
        harness.app,
        "PATCH",
        "/extensions/marimo.configuration/global",
        headers=key("no-global"),
        body=b"{}",
    )
    assert removed.status == 404
    malformed = await finished(
        harness.app,
        "PATCH",
        configuration_path,
        headers=key("bad-config-body"),
        body=b"{",
    )
    assert malformed.status == 400
