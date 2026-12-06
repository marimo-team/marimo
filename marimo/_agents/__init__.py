# Copyright 2026 Marimo. All rights reserved.
"""Send messages and observe agent connections in an editor notebook.

Each send publishes a new event, even if no agents are connected.
Any reader of the notebook's custom events can read the message.
"""

from marimo._agents._impl import broadcast, list, send, subscribe_connections
from marimo._runtime.agent_connections import AgentInfo

__all__ = ["AgentInfo", "broadcast", "list", "send", "subscribe_connections"]
