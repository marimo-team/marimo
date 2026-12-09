# Copyright 2026 Marimo. All rights reserved.
"""Settlement of pending model calls."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from marimo._core import protocol
from marimo._server.host import model_calls

if TYPE_CHECKING:
    from marimo._runtime.commands import InvokeModelFunctionCommand


@pytest.mark.parametrize("code", ["timeout", "removed"])
async def test_settled_model_call_ignores_late_reply(
    monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    monkeypatch.setattr(model_calls, "RPC_TIMEOUT_SECONDS", 0)
    commands: list[InvokeModelFunctionCommand] = []
    calls = model_calls.ModelCalls(commands.append)
    model_id = protocol.ModelId("table")
    replies: list[protocol.ModelPayload] = []
    settled = asyncio.Event()

    def reply(message: protocol.ModelPayload) -> None:
        replies.append(message)
        settled.set()

    calls.send(
        model_id,
        protocol.SendModelRequest(
            message={
                "contract": "marimo.rpc.v1",
                "type": "call",
                "function": "get_size_bytes",
                "args": {},
            }
        ),
        reply,
    )
    if code == "removed":
        calls.forget(model_id)
    await asyncio.wait_for(settled.wait(), 5)

    [command] = commands
    calls.finish(
        command.function_call_id,
        protocol.ModelPayload(
            id=model_id,
            payload={
                "contract": "marimo.rpc.v1",
                "type": "result",
                "value": {"size_bytes": 100},
            },
        ),
    )

    [result] = replies
    assert result.id == model_id
    assert isinstance(result.payload, dict)
    assert result.payload["contract"] == "marimo.rpc.v1"
    assert result.payload["type"] == "error"
    assert result.payload["code"] == code
