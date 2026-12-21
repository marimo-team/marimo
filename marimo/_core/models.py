# Copyright 2026 Marimo. All rights reserved.
"""Widget model state and pending requests."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import TYPE_CHECKING, Generic, TypeVar

import msgspec
from msgspec.structs import replace

from marimo._core import backend as be, protocol
from marimo._core.errors import Conflict

if TYPE_CHECKING:
    from collections.abc import Callable


_Command = TypeVar("_Command", be.ModelWrite, be.ModelCall)
_Response = TypeVar("_Response")


class PendingRequests(Generic[_Command, _Response]):
    """Match backend replies to requests until the model or runtime goes away."""

    def __init__(self) -> None:
        self._pending: dict[
            str, tuple[_Command, asyncio.Future[_Response]]
        ] = {}

    async def send(
        self, command: _Command, submit: Callable[[_Command], None]
    ) -> _Response:
        reply: asyncio.Future[_Response] = (
            asyncio.get_running_loop().create_future()
        )
        self._pending[command.id] = (command, reply)
        try:
            submit(command)
            return await reply
        finally:
            self._pending.pop(command.id, None)

    def take(
        self, command_id: str
    ) -> tuple[_Command, asyncio.Future[_Response]] | None:
        pending = self._pending.pop(command_id, None)
        if pending is None or pending[1].done():
            return None
        return pending

    def cancel(self, model_id: protocol.ModelId | None = None) -> None:
        for command, reply in list(self._pending.values()):
            if model_id is None or command.model_id == model_id:
                del self._pending[command.id]
                if not reply.done():
                    reply.set_exception(
                        Conflict(
                            f"Model {command.model_id} is no longer available"
                        )
                    )


def _same_value(left: protocol.JsonValue, right: protocol.JsonValue) -> bool:
    # Python equates True and 1, even inside lists and dictionaries.
    return msgspec.json.encode(
        left, order="deterministic"
    ) == msgspec.json.encode(right, order="deterministic")


def apply_patch(
    model: protocol.Model, patch: protocol.ModelPatch
) -> tuple[protocol.Model, protocol.ModelPatch] | None:
    """Return the new snapshot record and only the fields that changed."""
    # The backend or write caller can mutate nested values after publication.
    changed = {
        key: deepcopy(value)
        for key, value in patch.state.items()
        if key not in model.state or not _same_value(model.state[key], value)
    }
    if not changed:
        return None
    return replace(model, state=model.state | changed), replace(
        patch, state=changed
    )
