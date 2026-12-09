# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from marimo._config.config import DEFAULT_CONFIG
from marimo._server.configuration import reconfigure_services


@pytest.mark.parametrize("has_servers", [False, True])
async def test_empty_mcp_configuration_disconnects_existing_servers(
    has_servers,
):
    client = SimpleNamespace(
        servers={"existing": object()} if has_servers else {},
        configure=AsyncMock(),
    )
    with patch("marimo._server.ai.mcp.get_mcp_client", return_value=client):
        await reconfigure_services(
            DEFAULT_CONFIG, SimpleNamespace(start_lsp_server=AsyncMock())
        )
    if has_servers:
        client.configure.assert_awaited_once_with(DEFAULT_CONFIG.mcp)
    else:
        client.configure.assert_not_awaited()
