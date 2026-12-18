# Copyright 2026 Marimo. All rights reserved.
"""Notebook extension operations and events served by marimo."""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeAlias

from marimo._core.stream import event_name
from marimo._server.extensions.breakpoints import _generated as breakpoints
from marimo._server.extensions.configuration import _generated as configuration

if TYPE_CHECKING:
    from marimo._core import protocol
    from marimo._server.host.bridge import SessionBridge

Call: TypeAlias = breakpoints.Call | configuration.Call
Operation: TypeAlias = type[breakpoints.Replace] | type[configuration.Set]
OPERATIONS = (*breakpoints.OPERATIONS, *configuration.OPERATIONS)
KINDS = frozenset(
    {
        event_name(breakpoints.MarimoBreakpointsEvent),
        event_name(configuration.MarimoConfigurationEvent),
    }
)


async def handle(call: Call, bridge: SessionBridge) -> protocol.api.Result:
    extensions = await bridge.extensions(call.params.notebook_id)
    if (
        isinstance(call, configuration.Set.Call)
        and call.body.source_id == "notebook"
    ):
        async with bridge.edit_notebook_file(call.params.notebook_id):
            return await extensions.handle(call)
    return await extensions.handle(call)
