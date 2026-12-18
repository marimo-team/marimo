# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import json
import sys
import time
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, Mock, patch

import pytest
from starlette.requests import ClientDisconnect

from marimo._ast.app import App, InternalApp
from marimo._code_mode.screenshot_meta import (
    SCREENSHOT_AUTH_TOKEN_KEY,
    SCREENSHOT_FILE_KEY,
    SCREENSHOT_SERVER_URL_KEY,
)
from marimo._config.manager import get_default_config_manager
from marimo._core.code import code_fingerprint
from marimo._messaging.cell_output import CellOutput
from marimo._messaging.notification import (
    CellNotification,
    CompletedRunNotification,
    ConsumerCapabilities,
    ExecutionNotification,
)
from marimo._runtime.commands import (
    CancelRunCommand,
    ExecuteCellsCommand,
    ExecuteScratchpadCommand,
)
from marimo._runtime.scratch import SCRATCH_CELL_ID
from marimo._server.api.utils import enforce_consumer_capability
from marimo._server.scratchpad import ScratchCellListener
from marimo._session.extensions.extensions import QueueExtension
from marimo._session.notebook import AppFileManager
from marimo._session.session import SessionImpl
from marimo._session.state.session_view import SessionView
from marimo._session.types import KernelManager, QueueManager
from marimo._types.ids import CellId_t, SessionId
from marimo._utils.http import HTTPException
from marimo._utils.lists import first
from tests._server.api.endpoints.ws_helpers import (
    HEADERS as WS_HEADERS,
    assert_kernel_ready_response,
    create_response,
    receive_notification,
    receive_until,
)
from tests._server.mocks import (
    get_session_manager,
    get_single_notebook_id,
    run_cells,
    token_header,
    with_read_session,
    with_session,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from starlette.testclient import TestClient
    from starlette.types import Message, Scope

    from marimo._runtime.commands import CommandMessage
    from marimo._session.session import Session

SESSION_ID = SessionId("session-123")
HEADERS = {
    "Marimo-Session-Id": SESSION_ID,
    **token_header("fake-token"),
}
STABLE_SESSION_HEADER = "Marimo-Stable-Session-Id"


def _execute_scope(spec_version: str) -> Scope:
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/kernel/execute",
        "query_string": b"",
        "headers": [
            (key.lower().encode(), value.encode())
            for key, value in HEADERS.items()
        ],
    }


def _record_scratchpad(
    session: Session,
) -> tuple[list[object], Callable[..., None]]:
    captured: list[object] = []

    def capture(req: object, **_kwargs: object) -> None:
        captured.append(req)
        if isinstance(req, ExecuteScratchpadCommand):
            session.notify(
                ExecutionNotification(
                    "attempt",
                    SCRATCH_CELL_ID,
                    req.run_id,
                    "planned",
                    code_fingerprint=code_fingerprint(req.code),
                ),
                from_consumer_id=None,
            )
            session.notify(
                CompletedRunNotification(run_id=req.run_id),
                from_consumer_id=None,
            )

    return captured, capture


@pytest.fixture
def scratchpad_session(
    client: TestClient,
) -> Iterator[tuple[SessionImpl, Mock, Mock]]:
    task = Mock()
    task.is_alive.return_value = True
    kernel = Mock(
        spec=KernelManager,
        pid=42,
        kernel_task=task,
        supports_scratchpad_cancellation=True,
    )
    queue = Mock(spec=QueueManager)
    session = SessionImpl(
        initialization_id="notebook.py",
        session_consumer=None,
        session_view=SessionView(),
        kernel_manager=kernel,
        app_file_manager=AppFileManager.from_app(InternalApp(App())),
        config_manager=get_default_config_manager(current_path=None),
        ttl_seconds=None,
        extensions=[QueueExtension(queue)],
    )
    try:
        with patch.object(
            get_session_manager(client), "get_session", return_value=session
        ):
            yield session, kernel, queue
    finally:
        session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("spec_version", "read_error"),
    [("2.3", False), ("2.4", False), ("2.4", True)],
)
@pytest.mark.parametrize("running", [False, True], ids=["queued", "running"])
async def test_scratchpad_disconnect_cancels_run_once(
    client: TestClient,
    scratchpad_session: tuple[SessionImpl, Mock, Mock],
    spec_version: str,
    read_error: bool,
    running: bool,
) -> None:
    session, kernel, queue = scratchpad_session
    submitted: asyncio.Future[ExecuteScratchpadCommand] = (
        asyncio.get_running_loop().create_future()
    )
    reads = 0
    interrupted = asyncio.Event()
    kernel.interrupt_kernel.side_effect = interrupted.set

    def submit(command: CommandMessage) -> None:
        if isinstance(command, ExecuteScratchpadCommand):
            if running:
                session.notify(
                    ExecutionNotification(
                        "exec", SCRATCH_CELL_ID, command.run_id, "running"
                    ),
                    from_consumer_id=None,
                )
            submitted.set_result(command)

    async def receive() -> Message:
        nonlocal reads
        reads += 1
        if reads == 1:
            return {"type": "http.request", "body": b'{"code":"pass"}'}
        await submitted
        if read_error:
            raise OSError("connection lost")
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        assert message["type"] == "http.response.start"
        assert message["status"] == 200

    queue.put_control_request.side_effect = submit
    async with asyncio.timeout(2):
        await client.app(_execute_scope(spec_version), receive, send)
        if running:
            await interrupted.wait()

    assert reads == 2, "Expected one request body read and one disconnect read"
    run_id = submitted.result().run_id
    assert run_id is not None
    assert [
        call.args[0]
        for call in queue.put_control_request.call_args_list
        if isinstance(call.args[0], CancelRunCommand)
    ] == ([] if running else [CancelRunCommand(run_id=run_id)])
    assert kernel.interrupt_kernel.call_count == int(running)
    assert session.extensions.get(ScratchCellListener) is None
    assert not session.scratchpad_lock.locked()


@pytest.mark.asyncio
async def test_failed_send_cancels_scratchpad(
    client: TestClient, scratchpad_session: tuple[SessionImpl, Mock, Mock]
) -> None:
    session, kernel, queue = scratchpad_session

    def submit(command: CommandMessage) -> None:
        if not isinstance(command, ExecuteScratchpadCommand):
            return
        session.notify(
            ExecutionNotification(
                "exec", SCRATCH_CELL_ID, command.run_id, "running"
            ),
            from_consumer_id=None,
        )
        session.notify(
            CellNotification(
                cell_id=SCRATCH_CELL_ID,
                run_id=command.run_id,
                console=CellOutput.stdout("hello\n"),
            ),
            from_consumer_id=None,
        )

    incoming: asyncio.Queue[Message] = asyncio.Queue()
    incoming.put_nowait({"type": "http.request", "body": b'{"code":"pass"}'})

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body":
            assert message["body"].startswith(b"event: stdout\n")
            raise BrokenPipeError("client disconnected")

    queue.put_control_request.side_effect = submit
    # Older Starlette versions propagate the send error from a task group.
    with pytest.RaisesGroup(
        pytest.RaisesExc((ClientDisconnect, BrokenPipeError)),
        allow_unwrapped=True,
    ):
        await asyncio.wait_for(
            client.app(_execute_scope("2.4"), incoming.get, send), timeout=2
        )

    kernel.interrupt_kernel.assert_called_once()
    assert session.extensions.get(ScratchCellListener) is None
    assert not session.scratchpad_lock.locked()


class TestExecutionRoutes_EditMode:
    @staticmethod
    @with_session(SESSION_ID)
    def test_set_ui_element_value(client: TestClient) -> None:
        response = client.post(
            "/api/kernel/set_ui_element_value",
            headers=HEADERS,
            json={
                "objectIds": ["ui-element-1", "ui-element-2"],
                "values": ["value1", "value2"],
            },
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/json"
        assert "success" in response.json()

    @staticmethod
    @with_session(SESSION_ID)
    def test_function_call(client: TestClient) -> None:
        response = client.post(
            "/api/kernel/function_call",
            headers=HEADERS,
            json={
                "functionCallId": "call-123",
                "namespace": "namespace1",
                "functionName": "function1",
                "args": {"arg1": "value1"},
            },
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/json"
        assert "success" in response.json()

    @staticmethod
    @with_session(SESSION_ID)
    def test_set_model_value(client: TestClient) -> None:
        response = client.post(
            "/api/kernel/set_model_value",
            headers=HEADERS,
            json={
                "modelId": "model-1",
                "message": {
                    "method": "update",
                    "state": {"key": "value"},
                    "bufferPaths": [["a"], ["b"]],
                },
                "buffers": ["YnVmZmVyMQ==", "YnVmZmVyMg=="],
            },
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/json"
        assert "success" in response.json()

    @staticmethod
    @with_session(SESSION_ID)
    def test_interrupt(client: TestClient) -> None:
        session = get_session_manager(client).get_session(SESSION_ID)
        assert session is not None
        bridge = client.app.state.host_context.bridge  # type: ignore[union-attr]
        notebook = bridge.notebook_for_session(session)
        assert notebook is not None
        response = client.post(
            f"/api/marimo/v1/notebooks/{notebook.id}/runtime/interrupt",
            headers={**HEADERS, "Idempotency-Key": "interrupt"},
        )
        assert response.status_code == 202, response.text
        assert response.json()["state"]["status"] == "ready"

    @staticmethod
    @with_session(SESSION_ID)
    def test_kernel_status(client: TestClient) -> None:
        response = client.get("/api/kernel/status", headers=HEADERS)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/json"
        assert response.json()["state"] in ("running", "idle", "stopped")

    @staticmethod
    @with_session(SESSION_ID)
    def test_kernel_status_running(client: TestClient) -> None:
        from marimo._messaging.notification import CellNotification

        session = get_session_manager(client).get_session(SESSION_ID)
        assert session is not None
        # Seed a synthetic running cell the real kernel never emits, so a
        # concurrent idle broadcast for the notebook's own cells can't race
        # this assertion.
        session.session_view.cell_notifications[CellId_t("status-test")] = (
            CellNotification(cell_id=CellId_t("status-test"), status="running")
        )
        response = client.get("/api/kernel/status", headers=HEADERS)
        assert response.status_code == 200, response.text
        assert response.json()["state"] == "running"

    @staticmethod
    @with_session(SESSION_ID)
    def test_kernel_status_idle(client: TestClient) -> None:
        session = get_session_manager(client).get_session(SESSION_ID)
        assert session is not None
        session.session_view.cell_notifications.clear()
        response = client.get("/api/kernel/status", headers=HEADERS)
        assert response.status_code == 200, response.text
        assert response.json()["state"] == "idle"

    @staticmethod
    def test_restart_session(client: TestClient) -> None:
        with client.websocket_connect(
            f"/ws?session_id={SESSION_ID}&access_token=fake-token"
        ) as websocket:
            receive_until("kernel-ready", websocket)
        response = client.post("/api/kernel/restart_session", headers=HEADERS)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/json"
        assert "success" in response.json()

    @staticmethod
    @with_session(SESSION_ID)
    def test_run_cell(client: TestClient) -> None:
        response = run_cells(
            client,
            get_single_notebook_id(client),
            {
                "cell-1": "print('Hello, cell-1')",
                "cell-2": "print('Hello, cell-2')",
            },
            headers=HEADERS,
        )
        assert response.status_code == 202, response.text
        assert response.json()["origin"] == {
            "kind": "cells",
            "cell_ids": ["cell-1", "cell-2"],
        }

    @staticmethod
    @with_session(SESSION_ID)
    def test_run_scratchpad(client: TestClient) -> None:
        response = client.post(
            "/api/kernel/scratchpad/run",
            headers=HEADERS,
            json={"code": "print('Hello, scratchpad')"},
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/json"
        assert "success" in response.json()

    @staticmethod
    @with_session(SESSION_ID)
    def test_execute_with_stable_session_id(client: TestClient) -> None:

        session = get_session_manager(client).get_session(SESSION_ID)
        assert session is not None

        captured, capture = _record_scratchpad(session)

        with patch.object(session, "put_control_request", side_effect=capture):
            response = client.post(
                "/api/kernel/execute",
                headers={
                    STABLE_SESSION_HEADER: session.stable_id,
                    **token_header("fake-token"),
                },
                json={"code": "x = 1"},
            )

        assert response.status_code == 200, response.text
        scratchpad_commands = [
            command
            for command in captured
            if isinstance(command, ExecuteScratchpadCommand)
        ]
        assert len(scratchpad_commands) == 1
        assert scratchpad_commands[0].code == "x = 1"

    @staticmethod
    @with_session(SESSION_ID)
    def test_execute_rejects_conflicting_session_ids(
        client: TestClient,
    ) -> None:
        session = get_session_manager(client).get_session(SESSION_ID)
        assert session is not None

        response = client.post(
            "/api/kernel/execute",
            headers={
                **HEADERS,
                STABLE_SESSION_HEADER: session.stable_id,
            },
            json={"code": "x = 1"},
        )

        assert response.status_code == 400, response.text
        assert response.json() == {
            "detail": (
                "Marimo-Stable-Session-Id cannot be combined with "
                "Marimo-Session-Id."
            )
        }

    @staticmethod
    @with_session(SESSION_ID)
    def test_execute_rejects_unknown_stable_session_id(
        client: TestClient,
    ) -> None:
        response = client.post(
            "/api/kernel/execute",
            headers={
                STABLE_SESSION_HEADER: "sess-unknown",
                **token_header("fake-token"),
            },
            json={"code": "x = 1"},
        )

        assert response.status_code == 404, response.text
        assert response.json() == {
            "detail": "Invalid stable session id: sess-unknown"
        }

    @staticmethod
    @with_session(SESSION_ID)
    def test_execute_injects_screenshot_meta(client: TestClient) -> None:
        """Inject the trusted server URL, auth token, and notebook key
        so screenshots authenticate and attach to the active notebook.
        """
        from unittest.mock import PropertyMock

        session = get_session_manager(client).get_session(SESSION_ID)
        assert session is not None

        captured, capture = _record_scratchpad(session)

        for path in [None, "notebooks/my notebook.py"]:
            captured.clear()
            with (
                patch.object(
                    type(session.app_file_manager),
                    "path",
                    new_callable=PropertyMock,
                    return_value=path,
                ),
                patch.object(
                    session, "put_control_request", side_effect=capture
                ),
            ):
                response = client.post(
                    "/api/kernel/execute",
                    headers=HEADERS,
                    json={"code": "x = 1"},
                )

            assert response.status_code == 200, response.text

            scratchpad_cmds = [
                c for c in captured if isinstance(c, ExecuteScratchpadCommand)
            ]
            assert len(scratchpad_cmds) == 1, (
                f"expected one ExecuteScratchpadCommand, got {captured!r}"
            )
            http_req = scratchpad_cmds[0].request
            assert http_req is not None
            # Mock server uses host="localhost", port=1234, base_url=""
            assert http_req.meta[SCREENSHOT_SERVER_URL_KEY] == (
                "http://localhost:1234"
            )
            assert http_req.meta[SCREENSHOT_AUTH_TOKEN_KEY] == "fake-token"
            assert http_req.meta[SCREENSHOT_FILE_KEY] == (
                path or session.initialization_id
            )

    @staticmethod
    @with_session(SESSION_ID)
    def test_execute_attaches_cell_outputs_snapshot(
        client: TestClient,
    ) -> None:
        """`/api/kernel/execute` must populate `cell_outputs` from the
        session view so code_mode can expose `cell.output` and
        `cell.console_outputs`.  Regression guard: removing the
        construction line in the endpoint should fail this test.
        """

        from marimo._messaging.cell_output import CellChannel

        session = get_session_manager(client).get_session(SESSION_ID)
        assert session is not None

        # Seed the session view with an output for an existing cell so
        # we can assert it survives the round-trip to the command.
        cell_id = first(session.document.cell_ids)
        sample = CellOutput(
            channel=CellChannel.OUTPUT,
            mimetype="text/plain",
            data="42",
        )
        sample_console = CellOutput.stdout("hello\n")
        session.session_view.cell_notifications[cell_id] = CellNotification(
            cell_id=cell_id,
            output=sample,
            console=[sample_console],
        )

        captured, capture = _record_scratchpad(session)

        with patch.object(session, "put_control_request", side_effect=capture):
            response = client.post(
                "/api/kernel/execute",
                headers=HEADERS,
                json={"code": "x = 1"},
            )

        assert response.status_code == 200, response.text

        scratchpad_cmds = [
            c for c in captured if isinstance(c, ExecuteScratchpadCommand)
        ]
        assert len(scratchpad_cmds) == 1
        cell_outputs = scratchpad_cmds[0].cell_outputs
        assert cell_outputs is not None
        assert cell_outputs.output[cell_id] is sample
        assert cell_outputs.console_outputs[cell_id] == [sample_console]

    @staticmethod
    @with_session(SESSION_ID)
    def test_takeover_no_file_key(client: TestClient) -> None:
        response = client.post(
            "/api/kernel/takeover",
            headers=HEADERS,
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/json"
        assert response.json()["status"] == "ok"

    @staticmethod
    @with_session(SESSION_ID)
    def test_takeover_missing_session_id_header(client: TestClient) -> None:
        response = client.post(
            "/api/kernel/takeover",
            headers=token_header("fake-token"),
        )
        assert response.status_code == 400, response.text

    @staticmethod
    @with_session(SESSION_ID)
    def test_takeover_file_key(client: TestClient) -> None:
        response = client.post(
            "/api/kernel/takeover?file=test.py",
            headers=HEADERS,
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/json"
        assert response.json()["status"] == "ok"

    @staticmethod
    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="Skipping test on Windows due to websocket issues",
    )
    @pytest.mark.flaky(reruns=5)
    @with_session(SESSION_ID)
    def test_app_meta_request(client: TestClient) -> None:
        response = run_cells(
            client,
            get_single_notebook_id(client),
            {
                "test-1": (
                    "import marimo as mo\n"
                    "import json\n"
                    "request = dict(mo.app_meta().request)\n"
                    # user is not serializable
                    "request['user'] = bool(request['user'])\n"
                    "print(json.dumps(request))"
                )
            },
            headers=HEADERS,
        )
        assert response.status_code == 202, response.text

        # Sleep for 1 second (test)
        time.sleep(1.0)

        # Check keys
        app_meta_response = get_printed_object(client, "test-1")
        assert set(app_meta_response.keys()) == {
            "base_url",
            "cookies",
            "headers",
            "user",
            "meta",
            "path_params",
            "query_params",
            "url",
        }
        # Check no marimo in headers
        assert all(
            "marimo" not in header for header in app_meta_response["headers"]
        )
        # Check user is False
        assert app_meta_response["user"] is True


class TestExecutionRoutes_RunMode:
    @staticmethod
    @with_read_session(SESSION_ID)
    def test_set_ui_element_value(client: TestClient) -> None:
        response = client.post(
            "/api/kernel/set_ui_element_value",
            headers=HEADERS,
            json={
                "objectIds": ["ui-element-1", "ui-element-2"],
                "values": ["value1", "value2"],
            },
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/json"
        assert "success" in response.json()

    @staticmethod
    @with_read_session(SESSION_ID)
    def test_function_call(client: TestClient) -> None:
        response = client.post(
            "/api/kernel/function_call",
            headers=HEADERS,
            json={
                "functionCallId": "call-123",
                "namespace": "namespace1",
                "functionName": "function1",
                "args": {"arg1": "value1"},
            },
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/json"
        assert "success" in response.json()

    @staticmethod
    @with_read_session(SESSION_ID)
    def test_set_model_value(client: TestClient) -> None:
        response = client.post(
            "/api/kernel/set_model_value",
            headers=HEADERS,
            json={
                "modelId": "model-1",
                "message": {
                    "method": "update",
                    "state": {"key": "value"},
                    "bufferPaths": [["a"], ["b"]],
                },
                "buffers": ["YnVmZmVyMQ==", "YnVmZmVyMg=="],
            },
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"] == "application/json"
        assert "success" in response.json()

    @staticmethod
    @with_read_session(SESSION_ID)
    def test_interrupt(client: TestClient) -> None:
        session = get_session_manager(client).get_session(SESSION_ID)
        assert session is not None
        bridge = client.app.state.host_context.bridge  # type: ignore[union-attr]
        notebook = bridge.notebook_for_session(session)
        assert notebook is not None
        response = client.post(
            f"/api/marimo/v1/notebooks/{notebook.id}/runtime/interrupt",
            headers={**HEADERS, "Idempotency-Key": "read-interrupt"},
        )
        assert response.status_code == 403, response.text

    @staticmethod
    @with_read_session(SESSION_ID)
    def test_kernel_status(client: TestClient) -> None:
        response = client.get("/api/kernel/status", headers=HEADERS)
        assert response.status_code == 401, response.text

    @staticmethod
    @with_read_session(SESSION_ID)
    def test_restart_session(client: TestClient) -> None:
        response = client.post("/api/kernel/restart_session", headers=HEADERS)
        assert response.status_code == 401, response.text

    @staticmethod
    @with_read_session(SESSION_ID)
    def test_run_cell(client: TestClient) -> None:
        session = get_session_manager(client).get_session(SESSION_ID)
        assert session is not None
        bridge = client.app.state.host_context.bridge  # type: ignore[union-attr]
        notebook = bridge.notebook_for_session(session)
        assert notebook is not None
        response = client.post(
            f"/api/marimo/v1/notebooks/{notebook.id}/runtime/runs",
            headers={**HEADERS, "Idempotency-Key": "read-run"},
            json={"cells": [{"id": "cell-1"}]},
        )
        assert response.status_code == 403, response.text

    @staticmethod
    @with_read_session(SESSION_ID)
    def test_run_scratchpad(client: TestClient) -> None:
        response = client.post(
            "/api/kernel/scratchpad/run",
            headers=HEADERS,
            json={"code": "print('Hello, scratchpad')"},
        )
        assert response.status_code == 401, response.text

    @staticmethod
    @with_read_session(SESSION_ID)
    def test_takeover_no_file_key(client: TestClient) -> None:
        response = client.post("/api/kernel/takeover", headers=HEADERS)
        assert response.status_code == 401, response.text

    @staticmethod
    @pytest.mark.flaky(reruns=5)
    @with_session(SESSION_ID)
    def test_app_meta_request(client: TestClient) -> None:
        response = run_cells(
            client,
            get_single_notebook_id(client),
            {
                "test-1": (
                    "import marimo as mo\n"
                    "import json\n"
                    "request = dict(mo.app_meta().request)\n"
                    # user is not serializable
                    "request['user'] = bool(request['user'])\n"
                    "print(json.dumps(request))"
                )
            },
            headers=HEADERS,
        )
        assert response.status_code == 202, response.text

        # Sleep for .5 seconds
        time.sleep(0.5)

        # Check keys
        app_meta_response = get_printed_object(client, "test-1")
        assert set(app_meta_response.keys()) == {
            "base_url",
            "cookies",
            "headers",
            "user",
            "meta",
            "path_params",
            "query_params",
            "url",
        }
        # Check no marimo in headers
        assert all(
            "marimo" not in header for header in app_meta_response["headers"]
        )
        # Check user is True
        assert app_meta_response["user"] is True


def get_printed_object(
    client: TestClient, cell_id: CellId_t
) -> dict[str, object]:
    session = get_session_manager(client).get_session(SESSION_ID)
    assert session

    timeout = 4
    start = time.time()
    console = None
    while time.time() - start < timeout:
        if cell_id not in session.session_view.cell_notifications:
            time.sleep(0.1)
            continue
        console = first(
            session.session_view.cell_notifications[cell_id].console
        )
        if console:
            break
    assert console
    if console.mimetype in (
        "application/vnd.marimo+error",
        "application/vnd.marimo+traceback",
    ):
        pytest.fail(f"Console is an error: {console.data}")
    assert isinstance(console.data, str)
    return json.loads(console.data)


def test_takeover_transfers_edit_without_disconnect(
    client: TestClient,
) -> None:
    with client.websocket_connect(
        "/ws?session_id=ed1", headers=WS_HEADERS
    ) as editor:
        assert_kernel_ready_response(receive_notification(editor))
        with client.websocket_connect(
            "/ws?session_id=vw1", headers=WS_HEADERS
        ) as viewer:
            assert_kernel_ready_response(
                receive_notification(viewer),
                create_response(
                    {
                        "kiosk": True,
                        "resumed": True,
                        "consumer_capabilities": {
                            "edit": False,
                            "interact": True,
                        },
                    }
                ),
            )

            resp = client.post(
                "/api/kernel/takeover",
                headers={**WS_HEADERS, "Marimo-Session-Id": "vw1"},
            )
            assert resp.status_code == 200, resp.text

            ed = receive_until("consumer-capabilities", editor)
            vw = receive_until("consumer-capabilities", viewer)
            assert ed["data"]["consumer_capabilities"] == {
                "edit": False,
                "interact": True,
            }
            assert vw["data"]["consumer_capabilities"] == {
                "edit": True,
                "interact": True,
            }


def _app_state_for_consumer(caps: ConsumerCapabilities) -> object:
    app_state = MagicMock()
    app_state.require_current_session_id.return_value = "consumer-1"
    session = app_state.require_current_session.return_value
    session.room.get_consumer.return_value = object()
    session.room.get_capabilities.return_value = caps
    return app_state


def test_enforce_consumer_capability_blocks_viewer() -> None:
    # A default viewer is an interactor (edit=False); an edit-tier command is
    # still refused.
    app_state = _app_state_for_consumer(ConsumerCapabilities.INTERACTOR)
    command = ExecuteCellsCommand(execution_requests=[])
    with pytest.raises(HTTPException) as exc_info:
        enforce_consumer_capability(app_state, command)  # type: ignore[arg-type]
    assert exc_info.value.status_code == 403


def test_enforce_consumer_capability_allows_editor() -> None:
    app_state = _app_state_for_consumer(ConsumerCapabilities.EDITOR)
    command = ExecuteCellsCommand(execution_requests=[])
    enforce_consumer_capability(app_state, command)  # type: ignore[arg-type]
