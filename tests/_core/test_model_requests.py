# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from marimo._core import protocol
from marimo._core.model_requests import send_requested


def test_rpc_observation_keeps_args_as_received() -> None:
    items: list[protocol.JsonValue] = [False, 0, None, {}]
    message: dict[str, protocol.JsonValue] = {
        "contract": "marimo.rpc.v1",
        "type": "call",
        "function": "extension_method",
        "args": {"options": {"items": items}},
    }
    observed = send_requested(
        protocol.ModelId("widget"),
        protocol.SendModelRequest(message=message),
    )
    assert observed.message == message
    items.clear()
    assert observed.message != message
