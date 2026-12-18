# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
from dataclasses import asdict
from unittest.mock import MagicMock

import pytest

from marimo._dependencies.dependencies import DependencyManager
from marimo._mcp.code_server.lifespan import code_mcp_server_lifespan

pytest.importorskip("mcp", reason="MCP requires Python 3.10+")

from typing import TYPE_CHECKING

from mcp import Client
from starlette.applications import Starlette
from starlette.authentication import AuthCredentials, SimpleUser
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.testclient import TestClient

from marimo._ai._tools.types import CodeExecutionResult
from marimo._mcp.code_server.main import setup_code_mcp_server
from marimo._messaging.cell_output import CellChannel, CellOutput
from marimo._messaging.errors import MarimoExceptionRaisedError
from marimo._messaging.notification import (
    CellNotification,
    CompletedRunNotification,
    ExecutionNotification,
)
from marimo._runtime.commands import (
    CancelRunCommand,
    ExecuteScratchpadCommand,
)
from marimo._runtime.scratch import SCRATCH_CELL_ID
from marimo._server.api.middleware import AuthBackend
from marimo._session.model import ConnectionState
from tests._server.mocks import get_mock_session_manager
from tests._server.test_scratchpad import _FakeSession

if TYPE_CHECKING:
    from starlette.requests import HTTPConnection


def create_test_app() -> Starlette:
    """Create a test Starlette app with Code MCP server."""
    app = Starlette(
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=AuthBackend(should_authenticate=False),
            ),
        ],
    )
    app.state.session_manager = get_mock_session_manager()
    setup_code_mcp_server(app)
    return app


def test_code_mcp_server_starts_up():
    """Test that Code MCP server can be set up and routes are registered."""
    app = create_test_app()

    assert hasattr(app.state, "code_mcp")
    assert any("/mcp" in str(route.path) for route in app.routes)


def test_code_mcp_server_requires_supported_mcp_version(monkeypatch):
    from marimo._cli.errors import MarimoCLIMissingDependencyError

    has_required_version = MagicMock(return_value=False)
    has_mcp = MagicMock(return_value=True)
    get_version = MagicMock(return_value="1.9.0")
    monkeypatch.setattr(
        DependencyManager.mcp,
        "has_required_version",
        has_required_version,
    )
    monkeypatch.setattr(DependencyManager.mcp, "has", has_mcp)
    monkeypatch.setattr(DependencyManager.mcp, "get_version", get_version)

    with pytest.raises(
        MarimoCLIMissingDependencyError,
        match=r"MCP SDK 1\.9\.0 is not supported",
    ):
        setup_code_mcp_server(Starlette())

    has_required_version.assert_called_once_with(quiet=True)
    has_mcp.assert_called_once_with(quiet=True)
    get_version.assert_called_once_with()


async def test_code_mcp_server_supports_modern_protocol():
    """The v2 code server should expose its tools over the modern protocol."""
    app = create_test_app()
    async with Client(app.state.code_mcp) as client:
        tools = await client.list_tools()

        assert client.protocol_version == "2026-07-28"
        assert {tool.name for tool in tools.tools} == {
            "execute_code",
            "list_sessions",
        }


async def test_code_mcp_server_requires_edit_scope():
    """Test that Code MCP server validates 'edit' scope is present."""

    class MockAuthBackendNoEdit:
        async def authenticate(self, conn: HTTPConnection):
            del conn
            return AuthCredentials(scopes=["read"]), SimpleUser("test_user")

    app_no_edit = Starlette(
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=MockAuthBackendNoEdit(),
            ),
        ],
    )
    app_no_edit.state.session_manager = get_mock_session_manager()
    setup_code_mcp_server(app_no_edit)

    client = TestClient(app_no_edit, raise_server_exceptions=False)
    response = client.get("/mcp/server")
    assert response.status_code == 403

    class MockAuthBackendWithEdit:
        async def authenticate(self, conn: HTTPConnection):
            del conn
            return AuthCredentials(scopes=["edit"]), SimpleUser("test_user")

    app_with_edit = Starlette(
        middleware=[
            Middleware(
                AuthenticationMiddleware,
                backend=MockAuthBackendWithEdit(),
            ),
        ],
    )
    setup_code_mcp_server(app_with_edit)
    async with code_mcp_server_lifespan(app_with_edit):
        app_with_edit.state.session_manager = get_mock_session_manager()
        client_with_edit = TestClient(app_with_edit)
        response = client_with_edit.get("/mcp/server")
        assert response.status_code != 403


def _make_mock_session(
    *,
    filename: str = "/path/to/notebook.py",
    connection_state: ConnectionState = ConnectionState.OPEN,
) -> MagicMock:
    """Create a mock session for testing."""
    session = MagicMock()
    session.app_file_manager.path = filename
    session.app_file_manager.filename = filename
    session.connection_state.return_value = connection_state
    session.session_view = MagicMock()
    session.session_view.cell_notifications = {}
    return session


class TestGetActiveNotebooks:
    def test_no_sessions_returns_empty(self):
        """get_active_notebooks returns empty list with no sessions."""
        app = create_test_app()
        assert app.state.session_manager.sessions == {}

    def test_session_lookup(self):
        """Sessions injected into the repository can be looked up."""
        app = create_test_app()
        sm = app.state.session_manager

        mock_session = _make_mock_session(filename="/path/to/nb.py")
        sm._repository._sessions["s1"] = mock_session
        assert sm.get_session("s1") is mock_session


class TestExecuteCode:
    @pytest.fixture
    def scratchpad_app(self) -> tuple[Starlette, _FakeSession]:
        app = create_test_app()
        session = _FakeSession(auto_complete=False)
        app.state.session_manager._repository._sessions["s1"] = session
        return app, session

    async def test_editor_initializes_the_notebook_first(self, scratchpad_app):
        app, session = scratchpad_app
        manager = app.state.session_manager
        async with manager.connection_lock("s1", session.initialization_id):
            async with Client(app.state.code_mcp) as client:
                result = await client.call_tool(
                    "execute_code", {"session_id": "s1", "code": "pass"}
                )
        assert result.structured_content["error"] == (
            "The notebook is connecting. Retry after it opens."
        )
        assert not session.instantiate_calls
        assert not session.control_requests

    async def test_session_not_found(self):
        app = create_test_app()
        async with Client(app.state.code_mcp) as client:
            result = await client.call_tool(
                "execute_code", {"session_id": "missing", "code": "2 + 2"}
            )
        assert result.structured_content == asdict(
            CodeExecutionResult(
                success=False,
                error="Session 'missing' not found. "
                "Use list_sessions to find valid session IDs.",
            )
        )

    @pytest.mark.parametrize(
        "state", ["queued", "running", "late-start", "legacy"]
    )
    async def test_execute_code_timeout(
        self, monkeypatch, scratchpad_app, state
    ):
        app, session = scratchpad_app
        session.supports_scratchpad_cancellation = state != "legacy"
        if state == "running":
            session.emit(
                ExecutionNotification("exec", SCRATCH_CELL_ID, None, "running")
            )
        monkeypatch.setattr(
            "marimo._mcp.code_server.main.EXECUTION_TIMEOUT", 0.01
        )

        async with Client(app.state.code_mcp) as client:
            result = await client.call_tool(
                "execute_code", {"session_id": "s1", "code": "2 + 2"}
            )
        assert result.structured_content == asdict(
            CodeExecutionResult(
                success=False,
                error="Execution timed out after 0.01s. "
                "The code may have run. Check before retrying.",
            )
        )
        command, *rest = session.control_requests
        assert isinstance(command, ExecuteScratchpadCommand)
        assert command.code == "2 + 2"
        init, http = session.instantiate_calls[0]
        assert not init.auto_run
        assert http is None
        if state in ("running", "legacy"):
            assert not rest
        else:
            assert rest == [CancelRunCommand(run_id=command.run_id)]
            assert not session.scratchpad_runs._runs
            if state == "late-start":
                session.start(session.run_id)
                await asyncio.sleep(0)
            else:
                session.notify(
                    CompletedRunNotification(
                        run_id=session.run_id, outcome="interrupted"
                    )
                )
        assert not session.scratchpad_runs._runs
        assert session.interrupt_count == 0
        assert not session.attached

    @pytest.mark.parametrize("running", [True, False])
    async def test_cancel_in_flight_tool_call(self, scratchpad_app, running):
        app, session = scratchpad_app
        async with Client(app.state.code_mcp) as client:
            call = asyncio.create_task(
                client.call_tool(
                    "execute_code", {"session_id": "s1", "code": "2 + 2"}
                )
            )
            await asyncio.wait_for(session.submitted.wait(), timeout=3)
            if running:
                session.start(session.run_id)
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call

            # Wait for the server to receive cancellation and release the lock.
            await asyncio.wait_for(
                session.scratchpad_lock.acquire(), timeout=3
            )
            session.scratchpad_lock.release()

        _, *rest = session.control_requests
        assert rest == (
            [] if running else [CancelRunCommand(run_id=session.run_id)]
        )
        assert not session.attached
        session.notify(
            CompletedRunNotification(
                run_id=session.run_id, outcome="interrupted"
            )
        )
        assert not session.scratchpad_runs._runs
        assert session.interrupt_count == 0

    @pytest.mark.parametrize("success", [True, False], ids=["output", "error"])
    async def test_execute_code_result(self, scratchpad_app, success):
        app, session = scratchpad_app
        error = "ValueError: invalid value"
        if success:
            output = CellOutput(
                channel=CellChannel.OUTPUT, mimetype="text/plain", data="4"
            )
        else:
            output = CellOutput(
                channel=CellChannel.MARIMO_ERROR,
                mimetype="application/vnd.marimo+error",
                data=[MarimoExceptionRaisedError(error, "ValueError", None)],
            )

        async with Client(app.state.code_mcp) as client:
            call = asyncio.create_task(
                client.call_tool(
                    "execute_code", {"session_id": "s1", "code": "2 + 2"}
                )
            )
            await asyncio.wait_for(session.submitted.wait(), timeout=3)
            planned = ExecutionNotification(
                "exec", SCRATCH_CELL_ID, session.run_id, "planned"
            )
            idle = CellNotification(
                cell_id=SCRATCH_CELL_ID,
                status="idle",
                run_id=session.run_id,
                execution_id="exec",
                output=output,
                console=[
                    CellOutput.stdout("hello\n"),
                    CellOutput.stderr("warn\n"),
                ],
            )
            for notification in (planned, idle):
                session.session_view.add_notification(notification)
                session.notify(notification)
            session.notify(CompletedRunNotification(run_id=session.run_id))
            result = await asyncio.wait_for(call, timeout=3)

        assert result.structured_content == asdict(
            CodeExecutionResult(
                success=success,
                output="4" if success else None,
                output_mimetype=output.mimetype,
                stdout=["hello\n"],
                stderr=["warn\n"],
                errors=[] if success else [error],
            )
        )
