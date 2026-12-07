# Copyright 2026 Marimo. All rights reserved.
"""Translate a widget comm's trait and buffer updates to host model state."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from threading import Lock, local
from typing import TYPE_CHECKING, Any

import msgspec

from marimo._core import protocol
from marimo._messaging.notification import (
    ModelClose,
    ModelClosedNotification,
    ModelCustom,
    ModelCustomNotification,
    ModelMessage,
    ModelOpen,
    ModelOutcomeNotification,
    ModelReportedNotification,
)
from marimo._messaging.notification_utils import broadcast_notification
from marimo._plugins.ui._impl.anywidget.utils import (
    PROTECTED_TRAITS,
    is_writable_buffer_path,
)
from marimo._runtime.commands import ModelUpdateMessage

if TYPE_CHECKING:
    from collections.abc import Callable

    from marimo._messaging.types import Stream

_BUFFER_KEYS = {"buffer_paths", "buffers"}


def decode_patch(
    patch: dict[str, Any], traits: dict[str, Any]
) -> tuple[ModelUpdateMessage, list[bytes]]:
    state = {k: v for k, v in patch.items() if k not in _BUFFER_KEYS}
    message = msgspec.convert(
        {"state": state, "bufferPaths": patch.get("buffer_paths", [])},
        ModelUpdateMessage,
    )
    buffers = msgspec.convert(patch.get("buffers", []), list[bytes])
    if len(message.buffer_paths) != len(buffers):
        raise ValueError("Each buffer needs one path")
    for path in message.buffer_paths:
        if not is_writable_buffer_path(path) or not isinstance(path[0], str):
            raise ValueError(
                "Expected a writable trait at the root of the buffer path"
            )
        if len(path) == 1:
            message.state.setdefault(path[0], None)
        elif path[0] not in state:
            raise ValueError("Buffer path has no matching trait")
    if (
        message.state.keys() & PROTECTED_TRAITS
        or not message.state.keys() <= traits.keys()
    ):
        raise ValueError("Unknown or read-only widget trait")
    return message, buffers


@dataclass
class HostCommModel:
    id: protocol.ModelId
    execution_id: protocol.ExecutionId
    stream: Stream
    traits: dict[str, Any] = field(default_factory=dict)
    _buffers: dict[tuple[str | int, ...], str] = field(default_factory=dict)
    _closed: bool = False
    _lock: Lock = field(default_factory=Lock)
    # Widget setters and their synchronous observers run on the request
    # thread. A file watcher on another thread publishes independently.
    _write: local = field(default_factory=local)

    def _buffer_state(self) -> dict[str, Any]:
        return {
            "buffer_paths": [list(path) for path in self._buffers],
            "buffers": list(self._buffers.values()),
        }

    def publish(self, message: ModelMessage) -> None:
        with self._lock:
            if self._closed:
                return
            if isinstance(message, ModelClose):
                self._closed = True
                self.traits.clear()
                self._buffers.clear()
                broadcast_notification(
                    ModelClosedNotification(self.id), self.stream
                )
                return
            if isinstance(message, ModelCustom):
                broadcast_notification(
                    ModelCustomNotification(
                        str(self.id), message.content, message.buffers
                    ),
                    self.stream,
                )
                return
            patch = dict(message.state)
            patch.pop("_esm", None)
            buffers = {
                tuple(path): base64.b64encode(buffer).decode("ascii")
                for path, buffer in zip(
                    message.buffer_paths, message.buffers, strict=True
                )
                if path and path[0] != "_esm"
            }
            # ipywidgets drops dictionary entries for extracted buffers.
            for path in buffers:
                if len(path) == 1 and isinstance(path[0], str):
                    patch.setdefault(path[0], None)
            old = self._buffers
            self._buffers = {p: b for p, b in old.items() if p[0] not in patch}
            self._buffers.update(buffers)
            self.traits.update(patch)
            if isinstance(message, ModelOpen) or message.esm_spec is not None:
                config = (
                    {"esm": msgspec.to_builtins(message.esm_spec)}
                    if message.esm_spec is not None
                    else {}
                )
                broadcast_notification(
                    ModelReportedNotification(
                        self.execution_id,
                        protocol.Model(
                            id=self.id,
                            contract="anywidget.v1",
                            config=config,
                            state=self.traits | self._buffer_state(),
                        ),
                    ),
                    self.stream,
                )
            else:
                if self._buffers != old:
                    patch.update(self._buffer_state())
                pending: set[str] | None = getattr(self._write, "keys", None)
                if pending is None:
                    self._outcome(patch, "applied", None)
                else:
                    pending.update(patch)

    def _outcome(
        self,
        state: dict[str, Any],
        outcome: protocol.ModelOutcome,
        request_id: str | None,
    ) -> None:
        broadcast_notification(
            ModelOutcomeNotification(
                protocol.ModelUpdate(id=self.id, outcome=outcome, state=state),
                request_id,
            ),
            self.stream,
        )

    def apply(
        self,
        patch: dict[str, Any],
        request_id: str,
        write: Callable[[ModelUpdateMessage, list[bytes]], None],
    ) -> bool:
        keys = set(patch)
        self._write.keys = keys
        try:
            with self._lock:
                message, buffers = decode_patch(patch, self.traits)
            # A widget callback can wait for a worker that sends a comm
            # message. Leave the model lock available to that worker.
            write(message, buffers)
        except Exception:
            with self._lock:
                self._outcome(
                    self.traits | self._buffer_state(), "failed", request_id
                )
            return False
        finally:
            del self._write.keys
        with self._lock:
            state = {k: self.traits[k] for k in keys if k in self.traits}
            if keys & _BUFFER_KEYS:
                state.update(self._buffer_state())
            self._outcome(state, "applied", request_id)
        return True

    def previous_traits(
        self, keys: set[str]
    ) -> tuple[ModelUpdateMessage, list[bytes]]:
        from copy import deepcopy

        with self._lock:
            buffers = {p: b for p, b in self._buffers.items() if p[0] in keys}
            return (
                ModelUpdateMessage(
                    state={key: deepcopy(self.traits[key]) for key in keys},
                    buffer_paths=[list(p) for p in buffers],
                ),
                [base64.b64decode(b) for b in buffers.values()],
            )
