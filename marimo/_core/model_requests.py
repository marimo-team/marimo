# Copyright 2026 Marimo. All rights reserved.
"""Capture accepted widget requests as received, independently of dispatch."""

from __future__ import annotations

from copy import deepcopy

from marimo._core import protocol


def update_requested(
    model_id: protocol.ModelId, state: dict[str, protocol.JsonValue]
) -> protocol.ModelUpdateRequested:
    return protocol.ModelUpdateRequested(id=model_id, state=deepcopy(state))


def send_requested(
    model_id: protocol.ModelId, request: protocol.SendModelRequest
) -> protocol.ModelSendRequested:
    return protocol.ModelSendRequested(
        id=model_id, message=deepcopy(request.message), buffers=request.buffers
    )
