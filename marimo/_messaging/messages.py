# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import Annotated

import msgspec

AGENT_MESSAGE_TYPE = "marimo.pair.agent-message"
AGENT_MESSAGE_V1 = "marimo.agents.message.v1"
MAX_AGENT_MESSAGE_BYTES = 65_536


class AgentMessage(msgspec.Struct, omit_defaults=True):
    message: object
    to: Annotated[str, msgspec.Meta(min_length=1)] | None
    sender: str | None = None


def validate_sender(sender: str | None) -> None:
    if sender is None:
        return
    if not isinstance(sender, str):
        raise TypeError("sender must be a string")
    if len(sender) > 64 or (sender and sender.splitlines() != [sender]):
        raise ValueError("sender must be one line of at most 64 characters")
