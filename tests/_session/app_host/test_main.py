# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import queue
from unittest.mock import Mock, patch

import msgspec
import pytest

from marimo._config.config import DEFAULT_CONFIG
from marimo._messaging.types import KernelMessage
from marimo._runtime.commands import (
    AppMetadata,
    CodeCompletionCommand,
    CommandMessage,
    StopKernelCommand,
    UpdateUIElementCommand,
)
from marimo._session.app_host.commands import (
    Channel,
    CreateKernelCmd,
    KernelCreatedResponse,
    StopKernelCmd,
    decode_mgmt_response,
    encode_kernel_command,
    encode_stream_message,
)
from marimo._session.app_host.main import (
    _handle_command,
    _handle_create_kernel,
    _handle_stop_kernel,
    _KernelInfo,
    _KernelQueues,
    _shutdown_all_kernels,
    _stream_collector_loop,
    _TaggedStreamQueue,
)


@pytest.mark.requires("zmq")
class TestTaggedStreamQueue:
    def test_put_tags_item_with_session_id(self) -> None:
        outbox: queue.Queue[object] = queue.Queue()
        tsq = _TaggedStreamQueue("s1", outbox)
        tsq.put("hello")
        assert outbox.get_nowait() == ("s1", "hello")

    def test_put_nowait_tags_item_with_session_id(self) -> None:
        outbox: queue.Queue[object] = queue.Queue()
        tsq = _TaggedStreamQueue("s1", outbox)
        tsq.put_nowait("hello")
        assert outbox.get_nowait() == ("s1", "hello")

    def test_get_raises_not_implemented(self) -> None:
        tsq = _TaggedStreamQueue("s1", queue.Queue())
        with pytest.raises(NotImplementedError):
            tsq.get()

    def test_get_nowait_raises_not_implemented(self) -> None:
        tsq = _TaggedStreamQueue("s1", queue.Queue())
        with pytest.raises(NotImplementedError):
            tsq.get_nowait()

    def test_empty_always_returns_true(self) -> None:
        outbox: queue.Queue[object] = queue.Queue()
        tsq = _TaggedStreamQueue("s1", outbox)
        tsq.put("something")
        assert tsq.empty() is True


@pytest.mark.requires("zmq")
class TestHandleCommand:
    def _make_kernel_info(
        self, session_id: str = "s1"
    ) -> tuple[_KernelInfo, _KernelQueues]:
        queues = _KernelQueues(
            control=queue.Queue(),
            ui_element=queue.Queue(),
            completion=queue.Queue(),
            input=queue.Queue(),
        )
        info = _KernelInfo(thread=Mock(), queues=queues, session_id=session_id)
        return info, queues

    def _make_cmd_socket(
        self,
        session_id: str,
        channel: Channel,
        payload: CommandMessage | str,
    ) -> Mock:
        sock = Mock()
        sock.recv_multipart.return_value = [
            session_id.encode(),
            channel.value,
            encode_kernel_command(payload),
        ]
        return sock

    def test_routes_to_control_queue(self) -> None:
        info, queues = self._make_kernel_info()
        payload = StopKernelCommand()
        sock = self._make_cmd_socket("s1", Channel.CONTROL, payload)
        _handle_command(sock, {"s1": info})
        assert queues.control.get_nowait() == payload

    def test_routes_to_ui_element_queue(self) -> None:
        info, queues = self._make_kernel_info()
        payload = UpdateUIElementCommand(
            object_ids=["ui"], values=[1], token="token"
        )
        sock = self._make_cmd_socket("s1", Channel.UI_ELEMENT, payload)
        _handle_command(sock, {"s1": info})
        assert queues.ui_element.get_nowait() == payload

    def test_routes_to_completion_queue(self) -> None:
        info, queues = self._make_kernel_info()
        payload = CodeCompletionCommand(
            id="request", document="x", cell_id="cell"
        )
        sock = self._make_cmd_socket("s1", Channel.COMPLETION, payload)
        _handle_command(sock, {"s1": info})
        assert queues.completion.get_nowait() == payload

    def test_routes_to_input_queue(self) -> None:
        info, queues = self._make_kernel_info()
        sock = self._make_cmd_socket("s1", Channel.INPUT, "input_payload")
        _handle_command(sock, {"s1": info})
        assert queues.input.get_nowait() == "input_payload"

    def test_drops_command_for_unknown_session(self) -> None:
        """No error when session_id is not in the registry."""
        sock = self._make_cmd_socket(
            "unknown", Channel.CONTROL, StopKernelCommand()
        )
        _handle_command(sock, {})  # empty registry

    def test_drops_unknown_channel(self) -> None:
        info, queues = self._make_kernel_info()
        sock = Mock()
        sock.recv_multipart.return_value = [
            b"s1",
            b"bogus",
            b"payload",
        ]
        _handle_command(sock, {"s1": info})
        assert queues.control.empty()
        assert queues.ui_element.empty()
        assert queues.completion.empty()
        assert queues.input.empty()

    @pytest.mark.parametrize(
        "payload",
        [
            b"",
            b"\xc1",
            b"\xdb\xff\xff\xff\xff",
            b'{"type":"stop-kernel"}',
            b"cos\nsystem\n(S'id'\ntR.",
            b"\x80\x05\x95\x00\x00\x00\x00\x00\x00\x00\x00.",
        ],
    )
    def test_rejects_non_msgpack_payload(self, payload: bytes) -> None:
        info, queues = self._make_kernel_info()
        sock = Mock()
        sock.recv_multipart.return_value = [
            b"s1",
            Channel.CONTROL.value,
            payload,
        ]
        _handle_command(sock, {"s1": info})
        assert queues.control.empty()

    def test_drops_type_confused_payload(self) -> None:
        info, queues = self._make_kernel_info()
        sock = Mock()
        sock.recv_multipart.return_value = [
            b"s1",
            Channel.CONTROL.value,
            msgspec.msgpack.encode("input-only"),
        ]
        _handle_command(sock, {"s1": info})
        assert queues.control.empty()

    @pytest.mark.parametrize(
        "frames",
        [
            [],
            [b"s1"],
            [b"s1", Channel.CONTROL.value],
            [b"s1", Channel.CONTROL.value, b"payload", b"extra"],
            [b"\xff", Channel.CONTROL.value, b"payload"],
        ],
    )
    def test_drops_malformed_frames(self, frames: list[bytes]) -> None:
        info, queues = self._make_kernel_info()
        sock = Mock()
        sock.recv_multipart.return_value = frames
        _handle_command(sock, {"s1": info})
        assert queues.control.empty()

    def test_deeply_nested_payload_remains_schema_bounded(self) -> None:
        info, queues = self._make_kernel_info()
        deeply_nested = (
            b"\x82\xa4type\xabstop-kernel\xa1x" + b"\x91" * 10_000 + b"\xc0"
        )
        sock = Mock()
        sock.recv_multipart.return_value = [
            b"s1",
            Channel.CONTROL.value,
            deeply_nested,
        ]

        _handle_command(sock, {"s1": info})
        if not queues.control.empty():
            assert isinstance(queues.control.get_nowait(), StopKernelCommand)

    def test_recovers_from_decoder_recursion_error(self) -> None:
        info, queues = self._make_kernel_info()
        sock = self._make_cmd_socket(
            "s1", Channel.CONTROL, StopKernelCommand()
        )

        with patch(
            "marimo._session.app_host.main.decode_kernel_command",
            side_effect=[RecursionError, StopKernelCommand()],
        ):
            _handle_command(sock, {"s1": info})
            assert queues.control.empty()
            _handle_command(sock, {"s1": info})

        assert isinstance(queues.control.get_nowait(), StopKernelCommand)


@pytest.mark.requires("zmq")
class TestHandleStopKernel:
    def test_removes_from_registry_and_sends_stop_command(self) -> None:
        queues = _KernelQueues(
            control=queue.Queue(),
            ui_element=queue.Queue(),
            completion=queue.Queue(),
            input=queue.Queue(),
        )
        info = _KernelInfo(thread=Mock(), queues=queues, session_id="s1")
        kernels = {"s1": info}

        _handle_stop_kernel(StopKernelCmd(session_id="s1"), kernels)

        assert "s1" not in kernels
        assert isinstance(queues.control.get_nowait(), StopKernelCommand)

    def test_noop_for_unknown_session(self) -> None:
        _handle_stop_kernel(StopKernelCmd(session_id="unknown"), {})


@pytest.mark.requires("zmq")
class TestHandleCreateKernelFailure:
    def test_failure_sends_error_response(self) -> None:
        cmd = CreateKernelCmd(
            session_id="s1",
            configs={},
            app_metadata=AppMetadata(
                query_params={},
                cli_args={},
                app_config={},  # type: ignore[arg-type]
            ),
            user_config=DEFAULT_CONFIG,
            virtual_file_storage="shared_memory",
            redirect_console_to_browser=True,
            log_level=10,
        )
        kernels: dict[str, _KernelInfo] = {}
        outbox: queue.Queue[object] = queue.Queue()
        response_socket = Mock()

        with patch(
            "marimo._session.app_host.main.threading.Thread",
            side_effect=RuntimeError("thread failed"),
        ):
            _handle_create_kernel(cmd, kernels, outbox, response_socket)

        assert len(kernels) == 0
        response_socket.send.assert_called_once()
        resp = decode_mgmt_response(response_socket.send.call_args[0][0])
        assert isinstance(resp, KernelCreatedResponse)
        assert resp.success is False
        assert resp.session_id == "s1"
        assert "thread failed" in (resp.error or "")


@pytest.mark.requires("zmq")
class TestStreamCollectorLoop:
    def test_reads_outbox_and_sends_over_socket(self) -> None:
        outbox: queue.Queue[object] = queue.Queue()
        stream_socket = Mock()

        message = KernelMessage(b"hello")
        outbox.put(("s1", message))
        outbox.put(None)  # stop sentinel

        _stream_collector_loop(outbox, stream_socket)

        stream_socket.send_multipart.assert_called_once_with(
            [b"s1", encode_stream_message(message)]
        )

    def test_stops_on_none_sentinel(self) -> None:
        outbox: queue.Queue[object] = queue.Queue()
        stream_socket = Mock()

        outbox.put(None)
        _stream_collector_loop(outbox, stream_socket)

        stream_socket.send_multipart.assert_not_called()

    def test_continues_on_send_exception(self) -> None:
        outbox: queue.Queue[object] = queue.Queue()
        stream_socket = Mock()
        stream_socket.send_multipart.side_effect = [
            RuntimeError("send failed"),
            None,
        ]

        message1 = KernelMessage(b"msg1")
        message2 = KernelMessage(b"msg2")
        outbox.put(("s1", message1))
        outbox.put(("s2", message2))
        outbox.put(None)

        _stream_collector_loop(outbox, stream_socket)

        assert stream_socket.send_multipart.call_count == 2
        stream_socket.send_multipart.assert_any_call(
            [b"s1", encode_stream_message(message1)]
        )
        stream_socket.send_multipart.assert_any_call(
            [b"s2", encode_stream_message(message2)]
        )


@pytest.mark.requires("zmq")
class TestShutdownAllKernels:
    def test_sends_stop_command_to_all_kernels(self) -> None:
        queues1 = _KernelQueues(
            control=queue.Queue(),
            ui_element=queue.Queue(),
            completion=queue.Queue(),
            input=queue.Queue(),
        )
        queues2 = _KernelQueues(
            control=queue.Queue(),
            ui_element=queue.Queue(),
            completion=queue.Queue(),
            input=queue.Queue(),
        )
        kernels = {
            "s1": _KernelInfo(thread=Mock(), queues=queues1, session_id="s1"),
            "s2": _KernelInfo(thread=Mock(), queues=queues2, session_id="s2"),
        }

        _shutdown_all_kernels(kernels)

        assert isinstance(queues1.control.get_nowait(), StopKernelCommand)
        assert isinstance(queues2.control.get_nowait(), StopKernelCommand)
        assert len(kernels) == 0

    def test_continues_on_exception_and_clears(self) -> None:
        bad_queue = Mock()
        bad_queue.put.side_effect = RuntimeError("put failed")
        queues1 = _KernelQueues(
            control=bad_queue,
            ui_element=queue.Queue(),
            completion=queue.Queue(),
            input=queue.Queue(),
        )
        queues2 = _KernelQueues(
            control=queue.Queue(),
            ui_element=queue.Queue(),
            completion=queue.Queue(),
            input=queue.Queue(),
        )
        kernels = {
            "s1": _KernelInfo(thread=Mock(), queues=queues1, session_id="s1"),
            "s2": _KernelInfo(thread=Mock(), queues=queues2, session_id="s2"),
        }

        _shutdown_all_kernels(kernels)

        assert isinstance(queues2.control.get_nowait(), StopKernelCommand)
        assert len(kernels) == 0
