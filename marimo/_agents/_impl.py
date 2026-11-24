# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING

import msgspec

from marimo._messaging.messages import (
    MAX_AGENT_MESSAGE_BYTES,
    AgentMessage,
    validate_sender,
)
from marimo._runtime.agent_connections import AgentInfo

if TYPE_CHECKING:
    from collections.abc import Callable

    from marimo._runtime.runtime import Kernel


def _editor_kernel() -> Kernel:
    from marimo._runtime.context import safe_get_context
    from marimo._runtime.context.kernel_context import KernelRuntimeContext

    ctx = safe_get_context()
    while ctx is not None and ctx.parent is not None:
        ctx = ctx.parent
    if (
        not isinstance(ctx, KernelRuntimeContext)
        or ctx._kernel.app_metadata.agent_connection is None
    ):
        raise RuntimeError("Agent messaging requires a live editor notebook")
    return ctx._kernel


def _publish(message: object, to: str | None, sender: str | None) -> str:
    validate_sender(sender)
    encoded = msgspec.json.encode(message)
    if len(encoded) > MAX_AGENT_MESSAGE_BYTES:
        raise ValueError("Agent message exceeds 65,536 bytes of encoded JSON")

    connection = _editor_kernel().app_metadata.agent_connection
    assert connection is not None
    return connection.publish(
        AgentMessage(message=msgspec.Raw(encoded), to=to, sender=sender)
    )


def send(message: object, *, to: str, sender: str | None = None) -> str:
    """Publish a JSON message addressed to one Agent ID.

    Args:
        message (object): Content to encode as JSON.
        to (str): Stable Agent ID of the recipient.
        sender (str, optional): Unverified label of up to 64 characters.

    Returns:
        The Message ID after the host publishes the event.

    Readers of the notebook stream can see the message. Publication can
    succeed while the recipient is offline. Each call publishes a new event.
    """
    if not isinstance(to, str):
        raise TypeError("to must be a string")
    if not to:
        raise ValueError("to must not be empty")
    return _publish(message, to, sender)


def broadcast(message: object, *, sender: str | None = None) -> str:
    """Publish a JSON message addressed to all agents on the notebook.

    Args:
        message (object): Content to encode as JSON.
        sender (str, optional): Unverified label of up to 64 characters.

    Returns:
        The Message ID after the host publishes the event.

    Readers of the notebook stream can see the message. Publication can
    succeed with zero agents. Each call publishes a new event.
    """
    return _publish(message, None, sender)


def list() -> tuple[AgentInfo, ...]:  # noqa: A001
    """List distinct agents in current connection order.

    An empty tuple means no agents are connected. If the initial snapshot
    is pending, this function raises `RuntimeError`.
    """
    return _editor_kernel().agent_connections.current()


def subscribe_connections(
    callback: Callable[[tuple[AgentInfo, ...]], None],
) -> Callable[[], None]:
    """Call a subscriber when the agent list changes.

    Args:
        callback (Callable): Synchronous function that receives the new list.

    Returns:
        A function that removes the subscription. Repeated calls are safe.

    Use `list()` to read the current agents at registration. A busy kernel
    delays callbacks. A kernel restart removes subscriptions.
    """
    return _editor_kernel().agent_connections.subscribe(callback)
