# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

from marimo._server.host.backend import SessionBackend
from tests._server.api.endpoints.ws_helpers import headers, receive_event
from tests._server.host.drive import socket_snapshot

if TYPE_CHECKING:
    from starlette.testclient import TestClient


def test_breakpoint_replacements_reach_viewers_and_reconnects(
    client: TestClient,
) -> None:
    kind = "marimo.breakpoints"
    with client.websocket_connect(
        "/ws?session_id=editor", headers=headers("editor")
    ) as editor:
        opening = socket_snapshot(editor)
        notebook_id = next(
            e["data"]["notebook"]["id"]
            for e in opening
            if e["event"] == "notebook"
        )
        path = f"/api/marimo/v1/extensions/marimo.breakpoints/notebooks/{notebook_id}"
        with client.websocket_connect(
            "/ws?session_id=viewer&kiosk=true", headers=headers("viewer")
        ) as viewer:
            snapshot = socket_snapshot(viewer)
            empty = next(
                e["data"][kind] for e in snapshot if e["event"] == kind
            )
            assert empty["cells"] == {}
            legacy = client.post(
                "/api/kernel/pdb/breakpoints",
                headers=headers("editor"),
                json={"breakpoints": {"cell-1": [2]}},
            )
            assert legacy.status_code == 200
            assert legacy.json() == {"success": True}
            assert receive_event(viewer, kind)[kind]["cells"] == {
                "cell-1": [2]
            }
            body = {"cells": {"cell-1": [3, 1, 3]}}
            write = {**headers("editor"), "Idempotency-Key": "set-lines"}
            denied = client.put(
                path, headers={**write, **headers("viewer")}, json=body
            )
            assert denied.status_code == 403
            response = client.put(path, headers=write, json=body)
            assert response.status_code == 200, response.text
            expected = {**empty, "cells": {"cell-1": [1, 3]}}
            assert response.json() == expected
            update = receive_event(viewer, kind)
            assert update[kind] == expected
            assert update["request_id"] == "set-lines"
            assert (
                client.put(path, headers=write, json=body).json() == expected
            )
            for cells in ({"cell-1": [0]}, {"cell-1": [-1]}, {"": [1]}):
                rejected = client.post(
                    "/api/kernel/pdb/breakpoints",
                    headers=headers("editor"),
                    json={"breakpoints": cells},
                )
                assert rejected.status_code == 400, rejected.text
        with client.websocket_connect(
            "/ws?session_id=viewer&kiosk=true", headers=headers("viewer")
        ) as viewer:
            assert receive_event(viewer, kind) == {kind: expected}
            cleared = client.put(
                path,
                headers={**write, "Idempotency-Key": "clear-lines"},
                json={"cells": {}},
            )
            assert cleared.json() == empty
            assert receive_event(viewer, kind)[kind] == empty


def test_legacy_breakpoints_while_runtime_is_stopping(
    client: TestClient,
) -> None:
    with client.websocket_connect(
        "/ws?session_id=editor", headers=headers("editor")
    ) as editor:
        notebook_id = next(
            e["data"]["notebook"]["id"]
            for e in socket_snapshot(editor)
            if e["event"] == "notebook"
        )
        # Keep the session connected until the request reaches the handler.
        with patch.object(SessionBackend, "stop", autospec=True):
            stopping = client.delete(
                f"/api/marimo/v1/notebooks/{notebook_id}/runtime",
                headers={**headers("editor"), "Idempotency-Key": "stop"},
            )
            assert stopping.status_code == 202, stopping.text
            response = client.post(
                "/api/kernel/pdb/breakpoints",
                headers=headers("editor"),
                json={"breakpoints": {"cell-1": [1]}},
            )
        assert response.status_code == 409, response.text
        assert response.json()["type"] == "urn:marimo:problem:conflict"
