# Copyright 2026 Marimo. All rights reserved.
"""Widget model state and pending requests."""

from __future__ import annotations

import asyncio
from base64 import b64decode
from copy import deepcopy
from typing import TYPE_CHECKING, Generic, TypeVar

import msgspec
from msgspec.structs import replace

from marimo._core import backend as be, protocol
from marimo._core.errors import Conflict, HostError, Invalid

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

    def finish(
        self, command_id: str, resolve: Callable[[_Command], _Response]
    ) -> None:
        pending = self._pending.pop(command_id, None)
        if pending is None or pending[1].done():
            return
        command, reply = pending
        # Once removed, even runtime shutdown can no longer settle this request.
        try:
            reply.set_result(resolve(command))
        except HostError as exc:
            reply.set_exception(exc)
        except Exception:
            reply.set_exception(HostError("Invalid model response"))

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


def same_json_value(
    left: protocol.JsonValue, right: protocol.JsonValue
) -> bool:
    if left is right:
        return True
    if left != right:
        return False
    if isinstance(left, (dict, list)):
        # Most equal containers have identical encodings. Only walk the
        # ambiguous cases (1 vs 1.0 is equal, but 1 vs true is not).
        if msgspec.json.encode(
            left, order="deterministic"
        ) == msgspec.json.encode(right, order="deterministic"):
            return True
    return _same_boolean_types(left, right)


def _same_boolean_types(
    left: protocol.JsonValue, right: protocol.JsonValue
) -> bool:
    """Check values already known to compare equal in Python."""
    if isinstance(left, dict) and isinstance(right, dict):
        return all(_same_boolean_types(v, right[k]) for k, v in left.items())
    if isinstance(left, list) and isinstance(right, list):
        return all(
            _same_boolean_types(a, b) for a, b in zip(left, right, strict=True)
        )
    return isinstance(left, bool) == isinstance(right, bool)


_Path = tuple[str | int, ...]


def _valid_path(parent: protocol.JsonValue, path: _Path) -> bool:
    for index, part in enumerate(path):
        last = index == len(path) - 1
        if isinstance(parent, dict) and isinstance(part, str):
            if last:
                return part not in parent
            parent = parent.get(part)
        elif (
            isinstance(parent, list)
            and isinstance(part, int)
            and 0 <= part < len(parent)
        ):
            if last:
                return parent[part] is None
            parent = parent[part]
        else:
            return False
    return False


def validate_buffers(
    state: dict[str, protocol.JsonValue],
    paths: tuple[_Path, ...],
    buffers: tuple[protocol.Base64Buffer, ...],
) -> None:
    """Binary values occupy absent object keys or null slots in arrays."""
    if len(paths) != len(buffers):
        raise Invalid("Expected one buffer per path")
    if len(set(paths)) != len(paths):
        raise Invalid("Duplicate buffer path")
    if not all(_valid_path(state, path) for path in paths):
        raise Invalid("Invalid or occupied buffer path")


def fields(
    state: dict[str, protocol.JsonValue], paths: tuple[_Path, ...]
) -> set[str]:
    """Include fields that consist entirely of bytes and have no JSON key."""
    return state.keys() | {
        path[0] for path in paths if isinstance(path[0], str)
    }


def _buffers(
    record: protocol.Model | protocol.ModelPatch,
) -> dict[_Path, protocol.Base64Buffer]:
    return dict(
        zip(record.buffer_paths or (), record.buffers or (), strict=True)
    )


def _same_buffer(left: str | None, right: str | None) -> bool:
    if left == right:
        return True
    # Only unused bits in the final padded group can vary for equal bytes.
    return (
        left is not None
        and right is not None
        and len(left) == len(right)
        and left.endswith("=")
        and right.endswith("=")
        and left[:-4] == right[:-4]
        and b64decode(left[-4:]) == b64decode(right[-4:])
    )


def apply_patch(
    model: protocol.Model, patch: protocol.ModelPatch
) -> tuple[protocol.Model, protocol.ModelPatch] | None:
    """Return the new snapshot record and only the fields that changed."""
    changed_fields = {
        key
        for key, value in patch.state.items()
        if key not in model.state
        or not same_json_value(model.state[key], value)
    }
    previous = _buffers(model)
    incoming = _buffers(patch)
    touched = fields(patch.state, patch.buffer_paths or ())
    for path in previous.keys() | incoming.keys():
        root = path[0]
        if (
            isinstance(root, str)
            and root in touched
            and not _same_buffer(previous.get(path), incoming.get(path))
        ):
            changed_fields.add(root)
    if not changed_fields:
        return None
    # The backend or write caller can mutate nested values after publication.
    changed = {
        key: deepcopy(value)
        for key, value in patch.state.items()
        if key in changed_fields
    }
    state = {
        key: value
        for key, value in model.state.items()
        if key not in changed_fields
    } | changed
    changed_buffers = {
        path: data
        for path, data in incoming.items()
        if path[0] in changed_fields
    }
    current = {
        path: data
        for path, data in previous.items()
        if path[0] not in changed_fields
    } | changed_buffers
    version = model.version + 1
    return replace(
        model,
        version=version,
        state=state,
        buffers=tuple(current.values()) or msgspec.UNSET,
        buffer_paths=tuple(current) or msgspec.UNSET,
    ), replace(
        patch,
        version=version,
        state=changed,
        buffers=tuple(changed_buffers.values()) or msgspec.UNSET,
        buffer_paths=tuple(changed_buffers) or msgspec.UNSET,
    )
