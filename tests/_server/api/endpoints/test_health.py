# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING
from unittest.mock import Mock, patch

import pytest

from marimo import __version__
from marimo._server.api.endpoints.health import _is_gpu_available
from marimo._types.ids import SessionId
from tests._server.api.endpoints.ws_helpers import receive_notification
from tests._server.host.drive import socket_snapshot
from tests._server.mocks import (
    get_session_manager,
    token_header,
    with_session,
)

if TYPE_CHECKING:
    from starlette.testclient import TestClient

SESSION_ID = "session-123"
HEADERS = {
    "Marimo-Session-Id": SESSION_ID,
    **token_header("fake-token"),
}


def test_health(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "healthy"}
    response = client.get("/healthz")
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "healthy"}


def test_deferred_health(client: TestClient) -> None:
    response = client.get("/health?deferred=1")
    assert response.json() == {"status": "healthy", "deferred": True}


def test_status(client: TestClient) -> None:
    # Unauthorized
    response = client.get("/api/status")
    assert response.status_code == 401, response.text

    response = client.get("/api/status", headers=token_header())
    assert response.status_code == 200, response.text
    content = response.json()
    assert content["status"] == "healthy"
    assert len(content["filenames"]) == 0
    assert content["mode"] == "edit"
    assert content["sessions"] == 0
    assert content["version"] == __version__
    assert content["lsp_running"] is False
    assert content["python_version"] is not None


def test_version(client: TestClient) -> None:
    # Unauthorized
    response = client.get("/api/version")
    assert response.status_code == 401, response.text

    response = client.get("/api/version", headers=token_header())
    assert response.status_code == 200, response.text
    assert response.text == __version__


def test_sessions_requires_auth(client: TestClient) -> None:
    response = client.get("/api/sessions")
    assert response.status_code == 401, response.text


def test_sessions_empty(client: TestClient) -> None:
    response = client.get("/api/sessions", headers=token_header())
    assert response.status_code == 200, response.text
    assert response.json() == {}


@pytest.mark.parametrize("connection_id", [SESSION_ID, "session-456"])
def test_sessions_stable_id_survives_reconnect(
    client: TestClient, connection_id: str
) -> None:
    with client.websocket_connect(
        f"/ws?session_id={SESSION_ID}", headers=token_header()
    ) as websocket:
        snapshot = socket_snapshot(websocket)
        notebook_id = next(
            e["data"]["notebook"]["id"]
            for e in snapshot
            if e["event"] == "notebook"
        )
        assert receive_notification(websocket)["op"] == "kernel-ready"
        session = get_session_manager(client).get_session(
            SessionId(SESSION_ID)
        )
        assert session is not None
        expected = {
            "session_id": session.stable_id,
            "notebook_id": notebook_id,
            "filename": session.app_file_manager.filename,
            "path": session.app_file_manager.path,
        }
        response = client.get("/api/sessions", headers=token_header())
        assert response.status_code == 200, response.text
        assert response.json() == {SESSION_ID: expected}

    with client.websocket_connect(
        f"/ws?session_id={connection_id}", headers=token_header()
    ) as websocket:
        # The same connection rejoins its session; another resumes it.
        assert receive_notification(websocket)["op"] == (
            "alert" if connection_id == SESSION_ID else "kernel-ready"
        )
        response = client.get("/api/sessions", headers=token_header())
        assert response.status_code == 200, response.text
        assert response.json() == {connection_id: expected}


def test_sessions_stable_id_changes_after_restart(client: TestClient) -> None:
    with client.websocket_connect(
        f"/ws?session_id={SESSION_ID}", headers=token_header()
    ) as websocket:
        assert receive_notification(websocket)["op"] == "kernel-ready"
        response = client.get("/api/sessions", headers=token_header())
        assert response.status_code == 200, response.text
        previous = response.json()[SESSION_ID]

    response = client.post("/api/kernel/restart_session", headers=HEADERS)
    assert response.status_code == 200, response.text
    response = client.get("/api/sessions", headers=token_header())
    assert response.status_code == 200, response.text
    assert response.json() == {}

    with client.websocket_connect(
        f"/ws?session_id={SESSION_ID}", headers=token_header()
    ) as websocket:
        assert receive_notification(websocket)["op"] == "kernel-ready"
        response = client.get("/api/sessions", headers=token_header())
        assert response.status_code == 200, response.text
        current = response.json()[SESSION_ID]
        assert current["session_id"] != previous["session_id"]
        assert response.json() == {
            SESSION_ID: {**previous, "session_id": current["session_id"]}
        }


def test_memory(client: TestClient) -> None:
    # Unauthorized
    response = client.get("/api/status")
    assert response.status_code == 401, response.text

    response = client.get("/api/usage", headers=token_header())
    assert response.status_code == 200, response.text
    memory = response.json()["memory"]
    assert memory["total"] > 0
    assert memory["available"] > 0
    assert memory["used"] > 0
    assert memory["free"] > 0
    assert "has_cgroup_mem_limit" in memory
    assert isinstance(memory["has_cgroup_mem_limit"], bool)
    cpu = response.json()["cpu"]
    assert cpu["percent"] >= 0
    computer = response.json()["server"]
    assert computer["memory"] > 0
    # None, no active session
    computer = response.json()["kernel"]
    assert computer["memory"] is None


def test_connections(client: TestClient) -> None:
    # Unauthorized
    response = client.get("/api/status/connections")
    assert response.status_code == 401, response.text

    response = client.get("/api/status/connections", headers=token_header())
    assert response.status_code == 200, response.text
    assert response.json()["active"] == 0


@pytest.mark.parametrize("windows", [True, False])
def test_amd_smi_availability(windows: bool) -> None:
    with (
        patch(
            "marimo._server.api.endpoints.health.is_windows",
            return_value=windows,
        ),
        patch(
            "marimo._server.api.endpoints.health.DependencyManager.which",
            side_effect=lambda command: command == "amd-smi",
        ),
        patch("subprocess.run") as run,
    ):
        _is_gpu_available.cache_clear()
        try:
            assert _is_gpu_available() == (False if windows else "amd")
            if windows:
                run.assert_not_called()
            else:
                run.assert_called_once_with(
                    ["amd-smi", "monitor", "--vram-usage", "--json"],
                    capture_output=True,
                    text=True,
                    check=True,
                )
        finally:
            _is_gpu_available.cache_clear()


def test_usage_no_gpu(client: TestClient) -> None:
    with patch(
        "marimo._server.api.endpoints.health._is_gpu_available",
        return_value=False,
    ):
        response = client.get("/api/usage", headers=token_header())
    assert response.status_code == 200
    assert response.json()["gpu"] == []


def test_usage_rocm_gpu(client: TestClient) -> None:
    import pytest

    rocm_output = (
        "WARNING: AMD GPU device(s) is/are in a low-power state. "
        "Check power control/runtime_status\n"
        "\n"
        '{"card0": {"GPU use (%)": "0", '
        '"VRAM Total Memory (B)": "8573157376", '
        '"VRAM Total Used Memory (B)": "1069268992", '
        '"Card Series": "AMD Radeon RX 6600 XT", '
        '"Card Model": "0x73ff", '
        '"Card Vendor": "Advanced Micro Devices, Inc. [AMD/ATI]", '
        '"Card SKU": "N/A", '
        '"Subsystem ID": "0x6501", '
        '"Device Rev": "0xc1", '
        '"Node ID": "1", '
        '"GUID": "59111", '
        '"GFX Version": "gfx1032"}}'
    )

    with (
        patch(
            "marimo._server.api.endpoints.health._is_gpu_available",
            return_value="rocm",
        ),
        patch(
            "subprocess.run",
        ) as mock_run,
    ):
        mock_run.return_value.stdout = rocm_output
        mock_run.return_value.stderr = ""
        response = client.get("/api/usage", headers=token_header())
    assert response.status_code == 200
    assert "WARNING" not in response.text
    gpu = response.json()["gpu"]
    assert len(gpu) == 1
    assert gpu[0]["index"] == 0
    assert gpu[0]["name"] == "AMD Radeon RX 6600 XT"
    memory = gpu[0]["memory"]
    assert memory["total"] == 8573157376
    assert memory["used"] == 1069268992
    assert memory["free"] == 8573157376 - 1069268992
    assert memory["percent"] == pytest.approx(1069268992 / 8573157376 * 100)


def test_usage_amd_smi_gpu(client: TestClient) -> None:
    import json

    # `amd-smi static --json`: the product name lives under asic.market_name.
    static_output = json.dumps(
        {
            "gpu_data": [
                {
                    "gpu": 0,
                    "asic": {"market_name": "AMD Radeon 8060S Graphics"},
                }
            ]
        }
    )
    # `amd-smi monitor --vram-usage --json`: values carry their own unit, and
    # on APUs (UMA) this reports the shared pool, not the small carveout that
    # `amd-smi metric` reports as total_vram. Numbers below are from a
    # Strix Halo APU: 28672 MB (28 GiB) total, 89 MB used.
    monitor_output = json.dumps(
        [
            {
                "gpu": 0,
                "xcp": 0,
                "vram_used": {"value": 89, "unit": "MB"},
                "vram_free": {"value": 28583, "unit": "MB"},
                "vram_total": {"value": 28, "unit": "GB"},
            },
            # One row per xcp; the same GPU must not be listed twice.
            {
                "gpu": 0,
                "xcp": 1,
                "vram_used": {"value": 0, "unit": "MB"},
                "vram_free": {"value": 28672, "unit": "MB"},
                "vram_total": {"value": 28, "unit": "GB"},
            },
        ]
    )

    with (
        patch(
            "marimo._server.api.endpoints.health._is_gpu_available",
            return_value="amd",
        ),
        patch("subprocess.run") as mock_run,
    ):
        mock_run.side_effect = [
            Mock(stdout=static_output, stderr=""),
            Mock(stdout=monitor_output, stderr=""),
        ]
        response = client.get("/api/usage", headers=token_header())
    assert response.status_code == 200
    gpu = response.json()["gpu"]
    assert len(gpu) == 1
    assert gpu[0]["index"] == 0
    assert gpu[0]["name"] == "AMD Radeon 8060S Graphics"
    memory = gpu[0]["memory"]
    assert memory["total"] == 28 * 1024**3
    assert memory["used"] == 89 * 1024**2
    assert memory["free"] == 28583 * 1024**2
    assert memory["percent"] == pytest.approx(89 / 28672 * 100)


def test_usage_amd_smi_gpu_without_static(client: TestClient) -> None:
    import json

    monitor_output = json.dumps(
        [
            {
                "gpu": 0,
                "xcp": 0,
                "vram_used": {"value": 1, "unit": "GB"},
                "vram_total": {"value": 24, "unit": "GB"},
            }
        ]
    )

    with (
        patch(
            "marimo._server.api.endpoints.health._is_gpu_available",
            return_value="amd",
        ),
        patch("subprocess.run") as mock_run,
    ):
        # `amd-smi static` is unavailable, so the name falls back.
        mock_run.side_effect = [
            subprocess.CalledProcessError(1, "amd-smi"),
            Mock(stdout=monitor_output, stderr=""),
        ]
        response = client.get("/api/usage", headers=token_header())
    assert response.status_code == 200
    gpu = response.json()["gpu"]
    assert len(gpu) == 1
    assert gpu[0]["name"] == "AMD GPU"
    memory = gpu[0]["memory"]
    assert memory["total"] == 24 * 1024**3
    assert memory["used"] == 1 * 1024**3
    assert memory["free"] == 23 * 1024**3


@with_session(SESSION_ID)
def test_read_code(client: TestClient) -> None:
    response = client.get("/api/status/connections", headers=HEADERS)
    assert response.status_code == 200, response.text
    assert response.json()["active"] == 1


def test_environment_requires_edit_auth(client: TestClient) -> None:
    response = client.get("/api/environment")
    assert response.status_code == 401, response.text


def test_environment(client: TestClient) -> None:
    expected = {
        "marimo": "1.2.3",
        "editable": False,
        "location": "~/.venv/site-packages/marimo",
        "OS": "Darwin",
        "OS Version": "25.0",
        "Processor": "arm",
        "Python Version": "3.12.9",
        "Locale": "en_US",
        "Binaries": {"Browser": "--", "Node": "v22", "uv": "0.11"},
        "Dependencies": {"click": "8.4.2"},
        "Optional Dependencies": {"pandas": "3.0.0"},
        "Experimental Flags": {},
    }
    with patch(
        "marimo._server.api.endpoints.health.get_system_info",
        return_value=expected,
    ) as get_info:
        response = client.get("/api/environment", headers=token_header())

    assert response.status_code == 200, response.text
    assert response.json() == expected
    get_info.assert_called_once_with(redact_home=True)


def test_usage_without_psutil(client: TestClient) -> None:
    """psutil may not be available on all platforms (e.g. Android/Termux)."""
    import sys

    # Simulate psutil being uninstallable by hiding it from the import system.
    original = sys.modules.get("psutil", None)
    sys.modules["psutil"] = None  # type: ignore[assignment]
    try:
        response = client.get("/api/usage", headers=token_header())
    finally:
        if original is None:
            del sys.modules["psutil"]
        else:
            sys.modules["psutil"] = original

    assert response.status_code == 200, response.text
    body = response.json()
    memory = body["memory"]
    assert memory["total"] is None
    assert memory["available"] is None
    assert memory["used"] is None
    assert memory["free"] is None
    assert memory["percent"] is None
    assert memory["has_cgroup_mem_limit"] is False
    assert body["cpu"]["percent"] is None
    assert body["server"]["memory"] is None
    assert body["kernel"]["memory"] is None
