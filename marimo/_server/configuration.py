# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING

from marimo import _loggers
from marimo._server.ai.mcp.config import is_mcp_config_empty
from marimo._server.lsp import any_lsp_server_running

if TYPE_CHECKING:
    from marimo._config.config_schema import MarimoConfig
    from marimo._server.session_manager import SessionManager

LOGGER = _loggers.marimo_logger()


async def reconfigure_services(
    config: MarimoConfig, manager: SessionManager
) -> None:
    try:
        if any_lsp_server_running(config):
            await manager.start_lsp_server()
    except Exception:
        LOGGER.exception(
            "Could not start language servers after saving configuration"
        )

    try:
        from marimo._server.ai.mcp import get_mcp_client

        client = get_mcp_client()
        if not is_mcp_config_empty(config.mcp) or client.servers:
            await client.configure(config.mcp)
    except Exception:
        LOGGER.exception(
            "Could not reconfigure MCP servers after saving configuration"
        )
