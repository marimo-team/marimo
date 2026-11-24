# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import TYPE_CHECKING

from marimo import _loggers

if TYPE_CHECKING:
    from collections.abc import Callable

    from marimo._core.protocol import Attachment

LOGGER = _loggers.marimo_logger()


@dataclass(frozen=True)
class AgentInfo:
    """One selectable agent in a notebook.

    Args:
        id (str): Stable agent identity.
        name (str): Display name.
    """

    id: str
    name: str


def _agents(attachments: tuple[Attachment, ...]) -> tuple[AgentInfo, ...]:
    agents: dict[str, AgentInfo] = {}
    for attachment in attachments:
        identity = attachment.identity
        if attachment.kind == "agent" and identity and identity not in agents:
            agents[identity] = AgentInfo(identity, attachment.name or "Agent")
    return tuple(agents.values())


class AgentConnections:
    def __init__(self) -> None:
        self._attachments: tuple[Attachment, ...] | None = None
        self._subscribers: dict[
            object, Callable[[tuple[AgentInfo, ...]], object]
        ] = {}

    def current(self) -> tuple[AgentInfo, ...]:
        if self._attachments is None:
            raise RuntimeError(
                "The initial agent connection snapshot is pending"
            )
        return _agents(self._attachments)

    def update(self, attachments: tuple[Attachment, ...]) -> None:
        previous = self._attachments
        self._attachments = attachments
        agents = _agents(attachments)
        if previous is not None and _agents(previous) == agents:
            return
        for key in tuple(self._subscribers):
            callback = self._subscribers.get(key)
            if callback is not None:
                try:
                    result = callback(agents)
                    if inspect.isawaitable(result):
                        if inspect.iscoroutine(result):
                            result.close()
                        raise TypeError(
                            "Agent connection callbacks must be synchronous"
                        )
                except Exception:
                    LOGGER.exception("Agent connection callback failed")

    def subscribe(
        self, callback: Callable[[tuple[AgentInfo, ...]], None]
    ) -> Callable[[], None]:
        if not callable(callback) or inspect.iscoroutinefunction(callback):
            raise TypeError("Agent connection callbacks must be synchronous")
        key = object()
        self._subscribers[key] = callback

        def unsubscribe() -> None:
            self._subscribers.pop(key, None)

        return unsubscribe
