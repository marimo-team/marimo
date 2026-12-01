# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, patch

import pytest
from inline_snapshot import snapshot

from marimo._server.api.endpoints.config import _reconfigure_services
from marimo._utils.http import HTTPException
from tests._server.conftest import get_user_config_manager
from tests._server.mocks import token_header, with_session

if TYPE_CHECKING:
    from pathlib import Path

    from starlette.testclient import TestClient

URL = "/api/configuration"
HEADERS = {"Marimo-Session-Id": "session-123", **token_header("fake-token")}
CHANGE = {"path": ["display", "theme"], "value": "dark"}


def test_configuration_round_trip(client: TestClient) -> None:
    saved = client.post(
        URL, headers=HEADERS, json={"sourceId": "user", "changes": [CHANGE]}
    )
    assert saved.status_code == 200, saved.text
    configuration = saved.json()["configuration"]
    assert configuration["sourceConfig"]["display"]["theme"] == "dark"
    assert configuration["effectiveConfig"]["display"]["theme"] == "dark"
    assert {"path": ["display", "theme"], "sourceId": "user"} in configuration[
        "provenance"
    ]
    assert client.get(URL, headers=HEADERS).json() == saved.json()

    removed = client.post(
        URL,
        headers=HEADERS,
        json={
            "sourceId": "user",
            "changes": [{"path": ["display", "theme"], "unset": True}],
        },
    )
    assert removed.status_code == 200, removed.text
    assert (
        "theme"
        not in removed.json()["configuration"]["sourceConfig"]["display"]
    )
    assert (
        removed.json()["configuration"]["effectiveConfig"]["display"]["theme"]
        == "light"
    )


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({}, 400, "invalid_request"),
        ({"sourceId": "missing", "changes": []}, 404, "unknown_source"),
        (
            {"sourceId": "default", "changes": [CHANGE]},
            403,
            "read_only_source",
        ),
        (
            {
                "sourceId": "user",
                "changes": [{"path": ["server", "port"], "value": -1}],
            },
            422,
            "validation_error",
        ),
    ],
)
def test_configuration_errors(
    client: TestClient, body: dict, status: int, code: str
) -> None:
    response = client.post(URL, headers=HEADERS, json=body)
    assert response.status_code == status, response.text
    assert response.json()["success"] is False
    assert response.json()["error"]["code"] == code


def test_configuration_malformed_file(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "marimo.toml"
    path.write_text("[display\n")
    manager = get_user_config_manager(client)
    monkeypatch.setattr(
        manager.user_config_mgr, "get_config_path", lambda: str(path)
    )
    response = client.post(
        URL, headers=HEADERS, json={"sourceId": "user", "changes": [CHANGE]}
    )
    assert response.status_code == 500, response.text
    assert response.json()["error"]["code"] == "persistence_error"
    assert path.read_text() == "[display\n"


@with_session("session-123")
def test_configuration_capabilities(client: TestClient) -> None:
    with patch(
        "marimo._server.api.endpoints.config.enforce_consumer_capability",
        side_effect=HTTPException(status_code=403, detail="read-only"),
    ):
        read = client.get(URL, headers=HEADERS)
        assert read.status_code == 200, read.text
        assert all(
            not source["writable"]
            for source in read.json()["configuration"]["sources"]
        )
        with patch(
            "marimo._config.manager.UserConfigStore.edit_config"
        ) as edit:
            response = client.post(
                URL,
                headers=HEADERS,
                json={"sourceId": "user", "changes": [CHANGE]},
            )
            assert response.status_code == 403
            edit.assert_not_called()


def test_configuration_activation_failure(client: TestClient) -> None:
    with patch(
        "marimo._server.api.endpoints.config._reconfigure_services",
        new=AsyncMock(
            spec=_reconfigure_services,
            side_effect=RuntimeError("private detail"),
        ),
    ):
        response = client.post(
            URL,
            headers=HEADERS,
            json={"sourceId": "user", "changes": [CHANGE]},
        )
    assert response.status_code == 200, response.text
    assert response.json()["warnings"] == snapshot(
        [
            {
                "path": [],
                "message": "Configuration was saved, but could not be fully activated.",
            }
        ]
    )
    assert get_user_config_manager(client).get_config().display.theme == "dark"
