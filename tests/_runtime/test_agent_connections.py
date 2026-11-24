# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import pytest

from marimo._runtime.agent_connections import AgentConnections, AgentInfo


def test_pending_and_empty_snapshots_are_distinct() -> None:
    connections = AgentConnections()
    observed: list[tuple[AgentInfo, ...]] = []
    connections.subscribe(observed.append)
    with pytest.raises(RuntimeError, match="snapshot is pending"):
        connections.current()
    assert not observed

    connections.update(())
    assert connections.current() == ()
    assert observed == [()]
