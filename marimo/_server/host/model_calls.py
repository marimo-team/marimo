# Copyright 2026 Marimo. All rights reserved.
"""Match kernel function replies to accepted model calls."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import uuid4

from marimo._core import model_rpc, protocol
from marimo._runtime.commands import InvokeModelFunctionCommand
from marimo._types.ids import RequestId

if TYPE_CHECKING:
    from collections.abc import Callable

RPC_TIMEOUT_SECONDS = 30


@dataclass
class _Pending:
    model_id: protocol.ModelId
    timer: asyncio.TimerHandle
    reply: Callable[[protocol.ModelPayload], None]


class ModelCalls:
    def __init__(
        self, submit: Callable[[InvokeModelFunctionCommand], None]
    ) -> None:
        self._submit = submit
        self._pending: dict[str, _Pending] = {}

    def send(
        self,
        model_id: protocol.ModelId,
        body: protocol.SendModelRequest,
        reply: Callable[[protocol.ModelPayload], None],
    ) -> None:
        call = model_rpc.parse(body)
        call_id = RequestId(str(uuid4()))
        timer = asyncio.get_running_loop().call_later(
            RPC_TIMEOUT_SECONDS,
            self.finish,
            call_id,
            protocol.ModelPayload(
                id=model_id,
                payload=model_rpc.error("timeout", "The call timed out"),
            ),
        )
        self._pending[call_id] = _Pending(model_id, timer, reply)
        try:
            self._submit(
                InvokeModelFunctionCommand(
                    function_call_id=call_id,
                    namespace=model_id,
                    function_name=call.function,
                    args=call.args,
                )
            )
        except Exception:
            self._pending.pop(call_id, None)
            timer.cancel()
            raise

    def finish(self, call_id: str, message: protocol.ModelPayload) -> None:
        pending = self._pending.get(call_id)
        if pending is not None and pending.model_id == message.id:
            del self._pending[call_id]
            pending.timer.cancel()
            pending.reply(message)

    def forget(self, model_id: protocol.ModelId) -> None:
        for call_id, pending in tuple(self._pending.items()):
            if pending.model_id == model_id:
                self.finish(
                    call_id,
                    protocol.ModelPayload(
                        id=model_id,
                        payload=model_rpc.error(
                            "removed", "The model was removed"
                        ),
                    ),
                )
