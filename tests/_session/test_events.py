# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from unittest.mock import MagicMock, call

import pytest

from marimo._runtime.commands import ExecuteCellsCommand
from marimo._session.events import SessionEventBus
from marimo._session.extensions.extensions import QueueExtension


def test_required_queue_precedes_command_observers() -> None:
    bus = SessionEventBus()
    listeners = MagicMock()
    queue = QueueExtension(listeners.queue)
    bus.subscribe(listeners.first)
    bus.subscribe(queue)
    bus.subscribe(listeners.last)
    session = MagicMock()
    command = ExecuteCellsCommand(execution_requests=[])

    listeners.queue.put_control_request.side_effect = OSError("closed")
    with pytest.raises(OSError, match="closed"):
        bus.emit_received_command(session, command, None, required=queue)
    assert listeners.method_calls == [call.queue.put_control_request(command)]

    listeners.reset_mock()
    listeners.queue.put_control_request.side_effect = None
    listeners.first.on_received_command.side_effect = ValueError("observer")
    bus.emit_received_command(session, command, None, required=queue)
    assert listeners.method_calls == [
        call.queue.put_control_request(command),
        call.first.on_received_command(session, command, None),
        call.last.on_received_command(session, command, None),
    ]
