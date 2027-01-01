# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from unittest.mock import Mock, patch

import msgspec
import pytest

from marimo._runtime.commands import (
    CodeCompletionCommand,
    CommandMessage,
    ModelCommand,
    ModelUpdateMessage,
    SetBreakpointsCommand,
    StopKernelCommand,
    UpdateUIElementCommand,
)
from marimo._session.queue import route_control_request


class TestRouteControlRequest:
    def _make_queues(self) -> tuple[Mock, Mock, Mock]:
        return Mock(), Mock(), Mock()

    def test_completion_goes_to_completion_queue_only(self) -> None:
        control, completion, ui_element = self._make_queues()
        cmd = CodeCompletionCommand(id="r1", document="x.", cell_id="c1")

        route_control_request(cmd, control, completion, ui_element)

        completion.put.assert_called_once_with(cmd)
        control.put.assert_not_called()
        ui_element.put.assert_not_called()

    def test_breakpoints_go_to_completion_queue_only(self) -> None:
        # Breakpoints are drained off the main loop so they apply even while a
        # cell is executing (the control queue is blocked behind it).
        control, completion, ui_element = self._make_queues()
        cmd = SetBreakpointsCommand(breakpoints={"c1": [1, 2]})

        route_control_request(cmd, control, completion, ui_element)

        completion.put.assert_called_once_with(cmd)
        control.put.assert_not_called()
        ui_element.put.assert_not_called()

    def test_ui_element_goes_to_both_queues(self) -> None:
        control, completion, ui_element = self._make_queues()
        cmd = UpdateUIElementCommand(object_ids=["ui1"], values=[42])

        route_control_request(cmd, control, completion, ui_element)

        control.put.assert_called_once_with(cmd)
        ui_element.put.assert_called_once_with(cmd)
        completion.put.assert_not_called()

    def test_model_command_goes_to_both_queues(self) -> None:
        control, completion, ui_element = self._make_queues()
        cmd = ModelCommand(
            model_id="m1",
            message=ModelUpdateMessage(state={}, buffer_paths=[]),
            buffers=[],
        )

        route_control_request(cmd, control, completion, ui_element)

        control.put.assert_called_once_with(cmd)
        ui_element.put.assert_called_once_with(cmd)
        completion.put.assert_not_called()

    @pytest.mark.requires("opentelemetry")
    @pytest.mark.parametrize("raises", [False, True])
    def test_broken_injector_cannot_corrupt_ipc(self, raises: bool) -> None:
        def inject(carrier: dict[str, object]) -> None:
            carrier["baggage"] = "partial=value"
            if raises:
                raise RuntimeError("propagation failed")
            carrier["invalid"] = b"not a string"

        control, completion, ui = self._make_queues()
        command = StopKernelCommand(trace_context={"baggage": "stale=value"})
        with (
            patch("marimo._tracer._TRACING_AVAILABLE", True),
            patch("opentelemetry.propagate.inject", inject),
        ):
            route_control_request(command, control, completion, ui)

        payload = msgspec.msgpack.encode(control.put.call_args.args[0])
        assert (
            msgspec.msgpack.decode(payload, type=CommandMessage)
            == StopKernelCommand()
        )
        assert command.trace_context == {"baggage": "stale=value"}

    def test_regular_command_goes_to_control_queue_only(self) -> None:
        control, completion, ui_element = self._make_queues()
        cmd = StopKernelCommand()

        route_control_request(cmd, control, completion, ui_element)

        control.put.assert_called_once_with(cmd)
        completion.put.assert_not_called()
        ui_element.put.assert_not_called()
