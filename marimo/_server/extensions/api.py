# Copyright 2026 Marimo. All rights reserved.
"""Notebook extension operations and events served by marimo."""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeAlias

from marimo._core.stream import event_name
from marimo._server.extensions.breakpoints import _generated as breakpoints

if TYPE_CHECKING:
    from marimo._core import protocol
    from marimo._server.host.bridge import SessionBridge

Call: TypeAlias = breakpoints.Call
Operation: TypeAlias = type[breakpoints.Replace]
OPERATIONS = breakpoints.OPERATIONS
KINDS = frozenset({event_name(breakpoints.MarimoBreakpointsEvent)})


async def handle(call: Call, bridge: SessionBridge) -> protocol.api.Result:
    extensions = await bridge.extensions(call.params.notebook_id)
    return await extensions.handle(call)
