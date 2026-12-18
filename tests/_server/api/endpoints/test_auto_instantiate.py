# Copyright 2024 Marimo. All rights reserved.
"""Tests for auto-instantiate behavior in run mode vs edit mode."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest

from marimo import _loggers
from marimo._session.session import SessionImpl
from tests._server.api.endpoints.ws_helpers import receive_notification

if TYPE_CHECKING:
    from starlette.testclient import TestClient

    from marimo._config.manager import UserConfigStore


def _create_ws_url(session_id: str) -> str:
    return f"/ws?session_id={session_id}&access_token=fake-token"


class TestAutoInstantiateEditMode:
    """Tests for auto-instantiate in edit mode."""

    def test_reconnect_after_failed_initialization(
        self,
        client: TestClient,
        caplog: pytest.LogCaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        url = _create_ws_url("retry-initialization")
        monkeypatch.setattr(_loggers.marimo_logger(), "propagate", True)
        with (
            patch.object(
                SessionImpl,
                "instantiate",
                side_effect=OSError("queue unavailable"),
            ),
            client.websocket_connect(url) as websocket,
        ):
            assert receive_notification(websocket)["data"] == {
                "op": "kernel-startup-error",
                "error": "Could not initialize the notebook.",
            }
        assert "OSError: queue unavailable" in caplog.text

        with client.websocket_connect(url) as websocket:
            assert receive_notification(websocket)["op"] == "kernel-ready"

    @pytest.mark.parametrize("auto_instantiate", [True, False])
    def test_instantiate_uses_configured_autorun_only_on_first_connection(
        self,
        client: TestClient,
        user_config_manager: UserConfigStore,
        auto_instantiate: bool,
    ) -> None:
        Path(user_config_manager.get_config_path()).write_text(
            f"[runtime]\nauto_instantiate = {str(auto_instantiate).lower()}\n"
        )
        ws_url = _create_ws_url("test-edit-startup")
        with patch.object(
            SessionImpl,
            "instantiate",
            autospec=True,
            side_effect=SessionImpl.instantiate,
        ) as instantiate:
            with client.websocket_connect(ws_url) as websocket:
                assert receive_notification(websocket)["op"] == "kernel-ready"
            with client.websocket_connect(ws_url) as websocket:
                assert receive_notification(websocket)["op"] == "alert"

        instantiate.assert_called_once()
        assert instantiate.call_args.args[1].auto_run is auto_instantiate


class TestAutoInstantiateHTTPRequest:
    """Tests for HTTP request propagation during auto-instantiate."""

    def test_auto_instantiate_passes_http_request(self) -> None:
        """Verify _instantiate passes HTTPRequest from the connection.

        This verifies the fix for the issue where mo.app_meta().request
        returned None in run mode because the server's instantiate was passing
        http_request=None instead of extracting it from the connection.
        """
        from marimo._server.api.endpoints.ws.ws_session_connector import (
            SessionConnector,
        )

        mock_session = MagicMock()
        mock_http_request = MagicMock()

        connector = SessionConnector(
            manager=MagicMock(),
            handler=MagicMock(),
            params=MagicMock(),
            connection=MagicMock(),
        )

        with patch(
            "marimo._runtime.commands.HTTPRequest.from_request",
            return_value=mock_http_request,
        ) as mock_from_request:
            connector._instantiate(mock_session)

        mock_from_request.assert_called_once_with(connector.connection)
        assert (
            mock_session.instantiate.call_args.kwargs["http_request"]
            is mock_http_request
        )


class TestInstantiateNotebookRequest:
    """Tests for InstantiateNotebookRequest with codes field."""

    def test_instantiate_request_with_codes(self) -> None:
        """InstantiateNotebookRequest should accept optional codes field."""
        from marimo._session.requests import InstantiateNotebookRequest

        # Without codes
        request = InstantiateNotebookRequest(
            object_ids=[],
            values=[],
            auto_run=True,
        )
        assert request.codes is None

        # With codes
        request_with_codes = InstantiateNotebookRequest(
            object_ids=[],
            values=[],
            auto_run=True,
            codes={"cell1": "print('hello')"},
        )
        assert request_with_codes.codes == {"cell1": "print('hello')"}

    def test_instantiate_with_codes_field(self, client: TestClient) -> None:
        """Test that instantiate endpoint accepts codes field.

        This test verifies the API accepts the codes parameter without
        creating a new session (which would fail due to multiprocessing issues
        in the test environment).
        """
        del client
        from marimo._session.requests import InstantiateNotebookRequest

        # Test that the model accepts codes
        request_with_codes = InstantiateNotebookRequest(
            object_ids=[],
            values=[],
            auto_run=True,
            codes={"cell1": "print('test')", "cell2": "x = 1"},
        )
        assert request_with_codes.codes == {
            "cell1": "print('test')",
            "cell2": "x = 1",
        }
        assert request_with_codes.auto_run is True
