# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING

import msgspec
import pytest
from hypothesis import given, settings, strategies as st

from marimo._session.startup import SessionStartup

if TYPE_CHECKING:
    import zmq

    from marimo._session.app_host.commands import AppHostArgs
    from marimo._session.app_host.host import AppHost

_MSGPACK_VALUES = st.recursive(
    st.one_of(
        st.none(),
        st.booleans(),
        st.integers(min_value=-(2**63), max_value=2**64 - 1),
        st.floats(),
        st.binary(max_size=256),
        st.text(max_size=256),
    ),
    lambda children: st.one_of(
        st.lists(children, max_size=8),
        st.dictionaries(st.text(max_size=32), children, max_size=8),
    ),
    max_leaves=32,
)


@pytest.mark.requires("zmq")
class TestAppHostCommands:
    @settings(max_examples=500, deadline=None)
    @given(payload=st.binary(max_size=8_192))
    def test_arbitrary_bytes_cannot_escape_management_schemas(
        self, payload: bytes
    ) -> None:
        from marimo._session.app_host.commands import (
            decode_mgmt_command,
            decode_mgmt_response,
        )

        for decode in (decode_mgmt_command, decode_mgmt_response):
            try:
                decoded = decode(payload)
            except (msgspec.DecodeError, UnicodeDecodeError):
                continue
            assert isinstance(decoded, msgspec.Struct)

    @settings(max_examples=1_000, deadline=None)
    @given(
        payload=st.binary(max_size=8_192),
        channel_index=st.integers(min_value=0, max_value=3),
    )
    def test_arbitrary_bytes_cannot_escape_command_schema(
        self, payload: bytes, channel_index: int
    ) -> None:
        from marimo._session.app_host.commands import (
            Channel,
            decode_kernel_command,
        )

        channel = tuple(Channel)[channel_index]
        try:
            decoded = decode_kernel_command(payload, channel)
        except (msgspec.DecodeError, UnicodeDecodeError):
            return

        if channel is Channel.INPUT:
            assert isinstance(decoded, str)
        else:
            assert isinstance(decoded, msgspec.Struct)

    @settings(max_examples=500, deadline=None)
    @given(
        value=_MSGPACK_VALUES,
        channel_index=st.integers(min_value=0, max_value=3),
    )
    def test_arbitrary_msgpack_values_cannot_escape_command_schema(
        self, value: object, channel_index: int
    ) -> None:
        from marimo._session.app_host.commands import (
            Channel,
            decode_kernel_command,
        )

        channel = tuple(Channel)[channel_index]
        try:
            decoded = decode_kernel_command(
                msgspec.msgpack.encode(value), channel
            )
        except msgspec.DecodeError:
            return

        if channel is Channel.INPUT:
            assert isinstance(decoded, str)
        else:
            assert isinstance(decoded, msgspec.Struct)

    @settings(max_examples=1_000, deadline=None)
    @given(payload=st.binary(max_size=8_192))
    def test_arbitrary_bytes_cannot_escape_stream_schema(
        self, payload: bytes
    ) -> None:
        from marimo._session.app_host.commands import (
            KernelExited,
            decode_stream_message,
        )

        try:
            decoded = decode_stream_message(payload)
        except msgspec.DecodeError:
            return

        assert isinstance(decoded, (bytes, KernelExited))

    def test_commands_roundtrip(self) -> None:
        """All commands must survive encode/decode."""
        from marimo._config.config import DEFAULT_CONFIG
        from marimo._messaging.types import KernelMessage
        from marimo._runtime.commands import (
            AppMetadata,
            CodeCompletionCommand,
            ExecuteCellCommand,
            ExecuteCellsCommand,
            HTTPRequest,
            ModelCommand,
            ModelUpdateMessage,
            SetBreakpointsCommand,
            StopKernelCommand,
            UpdateUIElementCommand,
        )
        from marimo._session.app_host.commands import (
            Channel,
            CreateKernelCmd,
            KernelCommand,
            KernelCreatedResponse,
            KernelExited,
            ShutdownAppHostCmd,
            StopKernelCmd,
            decode_kernel_command,
            decode_mgmt_command,
            decode_mgmt_response,
            decode_stream_message,
            encode_kernel_command,
            encode_mgmt_command,
            encode_mgmt_response,
            encode_stream_message,
        )

        app_metadata = AppMetadata(
            query_params={},
            cli_args={},
            app_config={},  # type: ignore[arg-type]
        )
        user_config = DEFAULT_CONFIG.to_dict()

        # Test commands
        commands = [
            CreateKernelCmd(
                session_id="s1",
                configs={},
                app_metadata=app_metadata,
                user_config=user_config,
                config_overrides=(("runtime", "sql_default_limit"),),
                virtual_file_storage="shared_memory",
                redirect_console_to_browser=True,
                log_level=10,
            ),
            StopKernelCmd(session_id="s1"),
            ShutdownAppHostCmd(),
        ]

        for cmd in commands:
            data = encode_mgmt_command(cmd)
            restored = decode_mgmt_command(data)
            assert type(restored) is type(cmd)

        # Test responses
        responses = [
            KernelCreatedResponse(session_id="s1", success=True),
            KernelCreatedResponse(
                session_id="s1", success=False, error="boom"
            ),
        ]

        for resp in responses:
            data = encode_mgmt_response(resp)
            restored = decode_mgmt_response(data)
            assert type(restored) is type(resp)

        request = HTTPRequest(
            url={"path": "/run"},
            base_url={"path": "/"},
            headers={"content-type": "application/json"},
            query_params={"key": ["one", "two"]},
            path_params={"notebook": "app.py"},
            cookies={"session": "value"},
            meta={"tenant": "test"},
            user={"username": "user", "is_authenticated": True},
        )
        data_messages: list[tuple[Channel, KernelCommand]] = [
            (Channel.CONTROL, StopKernelCommand()),
            (
                Channel.CONTROL,
                ExecuteCellsCommand(
                    execution_requests=[
                        ExecuteCellCommand(cell_id="cell", code="x = 1")
                    ],
                    request=request,
                ),
            ),
            (
                Channel.UI_ELEMENT,
                UpdateUIElementCommand(
                    object_ids=["ui"], values=[1], token="token"
                ),
            ),
            (
                Channel.UI_ELEMENT,
                ModelCommand(
                    model_id="model",
                    message=ModelUpdateMessage(
                        state={"value": [1, 2]}, buffer_paths=[]
                    ),
                    buffers=[b"\x00\xff"],
                    token="model-token",
                ),
            ),
            (
                Channel.COMPLETION,
                CodeCompletionCommand(
                    id="request", document="x", cell_id="cell"
                ),
            ),
            (
                Channel.COMPLETION,
                SetBreakpointsCommand(breakpoints={"cell": [1, 3]}),
            ),
            (Channel.INPUT, "input"),
        ]

        for channel, message in data_messages:
            data = encode_kernel_command(message)
            assert decode_kernel_command(data, channel) == message

        kernel_message = KernelMessage(bytes(range(256)) * 4096)
        data = encode_stream_message(kernel_message)
        assert len(data) < len(kernel_message) + 16
        assert decode_stream_message(data) == kernel_message

        exited = KernelExited()
        data = encode_stream_message(exited)
        assert decode_stream_message(data) == exited

        with pytest.raises(msgspec.DecodeError):
            decode_stream_message(b"cos\nsystem\n(S'id'\ntR.")


@pytest.mark.requires("zmq")
class TestAppHostOnEmpty:
    def test_cleanup_fires_once_after_last_session_exits(self) -> None:
        import threading

        from marimo._session.app_host.host import AppHost

        fired = threading.Event()
        host = AppHost("/tmp/test_app.py", on_empty=fired.set)
        host._session_ids.update(("first", "second"))
        host._session_ids.remove("first")
        assert not host._fire_on_empty()
        assert not fired.is_set()
        host._session_ids.remove("second")
        assert host._fire_on_empty()
        assert fired.wait(timeout=5)
        assert not host._fire_on_empty()


@pytest.mark.requires("zmq")
class TestAppHostPool:
    def test_create_and_reuse(self) -> None:
        """Pool creates one host per file and reuses it."""
        from unittest.mock import patch

        from marimo._session.app_host.pool import AppHostPool

        pool = AppHostPool()
        with patch("marimo._session.app_host.pool.AppHost") as MockHost:
            MockHost.return_value.is_alive.return_value = True
            w1 = pool.get_or_create("/tmp/test_app1.py")
            w2 = pool.get_or_create("/tmp/test_app1.py")
            assert w1 is w2

    def test_different_files_get_different_hosts(self) -> None:
        """Different files get different app hosts."""
        from unittest.mock import patch

        from marimo._session.app_host.pool import AppHostPool

        pool = AppHostPool()
        with patch("marimo._session.app_host.pool.AppHost") as MockHost:
            MockHost.return_value.is_alive.return_value = True
            # Each call returns a new mock instance
            MockHost.side_effect = lambda *_a, **_kw: type(
                MockHost.return_value
            )()
            w1 = pool.get_or_create("/tmp/test_app1.py")
            w2 = pool.get_or_create("/tmp/test_app2.py")
            assert w1 is not w2

    def test_shutdown_stops_all(self) -> None:
        """Shutdown terminates all app hosts."""
        from unittest.mock import MagicMock

        from marimo._session.app_host.pool import AppHostPool

        pool = AppHostPool()
        w1, w2 = MagicMock(), MagicMock()
        pool._workers["/tmp/test_app1.py"] = w1
        pool._workers["/tmp/test_app2.py"] = w2

        pool.shutdown()

        w1.shutdown.assert_called_once()
        w2.shutdown.assert_called_once()
        assert len(pool._workers) == 0


def _host_without_peer() -> tuple[AppHost, AppHostArgs]:
    """An `AppHost` with bound sockets and a live process that never connects."""
    import subprocess
    import sys

    from marimo._session.app_host.connection import AppHostConnection
    from marimo._session.app_host.host import AppHost

    host = AppHost("/tmp/test_app.py")
    host._conn, args = AppHostConnection.create(host._file_path)
    host._process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"]
    )
    return host, args


def _connect_peer(
    socket: zmq.Socket[bytes], address: str, args: AppHostArgs
) -> None:
    if args.curve_keys is not None:
        socket.curve_serverkey = args.curve_keys.server_public
        socket.curve_publickey = args.curve_keys.client_public
        socket.curve_secretkey = args.curve_keys.client_secret
    socket.connect(address)


@pytest.mark.requires("zmq")
class TestAppHost:
    def test_start_and_shutdown(self) -> None:
        """App host starts and shuts down cleanly."""
        import time

        from marimo._session.app_host.host import AppHost

        app_host = AppHost("/tmp/test_app.py")
        app_host.start()
        assert app_host.is_alive()
        assert app_host.pid is not None

        app_host.shutdown()
        # shutdown() signals the subprocess but doesn't synchronously
        # wait for it to exit, so poll briefly for the process to die.
        deadline = time.monotonic() + 5.0
        while app_host.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not app_host.is_alive()

    def test_start_and_shutdown_over_curve_tcp(self) -> None:
        import time
        from unittest.mock import patch

        import zmq

        from marimo._session.app_host.host import AppHost

        if not zmq.has("curve"):
            pytest.skip("ZMQ CURVE is unavailable")

        real_has = zmq.has
        app_host = AppHost("/tmp/test_app.py")
        with patch.object(
            zmq,
            "has",
            side_effect=lambda feature: (
                False if feature == "ipc" else real_has(feature)
            ),
        ):
            app_host.start()

        assert app_host.is_alive()
        assert app_host._conn is not None
        assert app_host._conn.authenticator is not None
        app_host.shutdown()

        deadline = time.monotonic() + 5.0
        while app_host.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not app_host.is_alive()

    def test_stream_rejects_invalid_frames_and_recovers(self) -> None:
        import pickle
        import queue
        from unittest.mock import Mock, patch

        import zmq

        from marimo._messaging.types import KernelMessage
        from marimo._session.app_host.commands import encode_stream_message
        from marimo._session.app_host.host import AppHost

        host = AppHost("/tmp/test_app.py")
        stream_queue: queue.Queue[KernelMessage | None] = queue.Queue()
        host.register_stream("s1", stream_queue)

        message = KernelMessage(b'{"op":"still-alive"}')
        valid = encode_stream_message(message)
        stream = Mock()
        stream.recv_multipart.side_effect = [
            *(
                [b"s1", pickle.dumps(b"not-delivered", protocol=protocol)]
                for protocol in range(pickle.HIGHEST_PROTOCOL + 1)
            ),
            [b"s1"],
            [b"\xff", valid],
            [b"s1", b"\xc1"],
            [b"s1", b"\x91" * 10_000 + b"\xc0"],
            [b"s1", valid, b"extra"],
            [b"s1", valid],
            zmq.ContextTerminated(),
        ]
        host._conn = Mock(stream=stream)
        with patch.object(pickle, "loads") as loads:
            host._stream_receiver_loop()
            loads.assert_not_called()

        assert stream_queue.get_nowait() == message
        assert stream_queue.empty()

    @pytest.mark.parametrize(
        ("channel", "malformed"),
        [
            (
                b"control",
                {"type": "execute-cells", "cellIds": ["a"], "codes": []},
            ),
            (
                b"ui_element",
                {
                    "type": "update-ui-element",
                    "objectIds": ["ui"],
                    "values": [],
                },
            ),
        ],
        ids=["execute-cells", "update-ui-element"],
    )
    def test_kernel_runs_after_malformed_command(
        self, channel: bytes, malformed: dict[str, object]
    ) -> None:
        import queue

        from marimo._ast.app_config import _AppConfig
        from marimo._messaging.notification import CompletedRunNotification
        from marimo._messaging.serde import deserialize_kernel_message
        from marimo._messaging.types import KernelMessage
        from marimo._runtime.commands import (
            AppMetadata,
            ExecuteCellCommand,
            ExecuteCellsCommand,
        )
        from marimo._session.app_host.commands import Channel
        from marimo._session.app_host.host import AppHost

        host = AppHost("/tmp/test_app.py")
        stream: queue.Queue[KernelMessage | None] = queue.Queue()
        try:
            host.start()
            host.register_stream("s1", stream)
            assert host.create_kernel(
                session_id="s1",
                configs={},
                app_metadata=AppMetadata(
                    query_params={}, cli_args={}, app_config=_AppConfig()
                ),
                user_config={},
                virtual_file_storage=None,
                redirect_console_to_browser=False,
                log_level=30,
            ).success
            assert host._conn is not None
            host._conn.cmd.send_multipart(
                [b"s1", channel, msgspec.msgpack.encode(malformed)]
            )
            host.send_command(
                "s1",
                Channel.CONTROL,
                ExecuteCellsCommand(
                    execution_requests=[
                        ExecuteCellCommand(cell_id="a", code="x = 1")
                    ],
                    run_id="after-malformed",
                ),
            )
            while True:
                message = stream.get(timeout=5)
                assert message is not None
                notification = deserialize_kernel_message(message)
                if isinstance(notification, CompletedRunNotification):
                    assert notification.run_id == "after-malformed"
                    assert notification.outcome == "succeeded"
                    break
        finally:
            host.shutdown()

    def test_stop_kernel_and_shutdown_return_after_host_dies(self) -> None:
        import threading
        import time

        import zmq

        from marimo._ast.app_config import _AppConfig
        from marimo._runtime.commands import AppMetadata
        from marimo._session.app_host.host import AppHost

        host = AppHost("/tmp/test_app.py")
        host.start()
        assert host.create_kernel(
            session_id="s1",
            configs={},
            app_metadata=AppMetadata(
                query_params={}, cli_args={}, app_config=_AppConfig()
            ),
            user_config={},
            virtual_file_storage=None,
            redirect_console_to_browser=False,
            log_level=30,
        ).success
        assert host._conn is not None
        assert host._process is not None

        host._process.kill()
        # Wait until ZMQ drops the dead peer: a blocking send now hangs.
        deadline = time.monotonic() + 5
        while host._conn.mgmt.poll(0, zmq.POLLOUT):
            assert time.monotonic() < deadline
            time.sleep(0.01)

        closed = threading.Event()

        def close() -> None:
            host.stop_kernel("s1")
            host.shutdown()
            closed.set()

        threading.Thread(target=close, daemon=True).start()
        assert closed.wait(timeout=5)

    def test_create_kernel_waits_for_mgmt_peer(self) -> None:
        import threading

        import zmq

        from marimo._ast.app_config import _AppConfig
        from marimo._runtime.commands import AppMetadata
        from marimo._session.app_host.commands import (
            CreateKernelCmd,
            KernelCreatedResponse,
            decode_mgmt_command,
            encode_mgmt_response,
        )

        host, args = _host_without_peer()
        peer: zmq.Context[zmq.Socket[bytes]] = zmq.Context()
        try:
            response = peer.socket(zmq.PUSH)
            _connect_peer(response, args.response_addr, args)
            response.send(
                encode_mgmt_response(
                    KernelCreatedResponse(session_id="s1", success=True)
                )
            )
            # The host connects mgmt independently of response, so the
            # mgmt peer can arrive after the kernel is requested.
            mgmt = peer.socket(zmq.PULL)
            connect_mgmt = threading.Timer(
                0.2,
                lambda: _connect_peer(mgmt, args.mgmt_addr, args),
            )
            connect_mgmt.start()
            assert host.create_kernel(
                session_id="s1",
                configs={},
                app_metadata=AppMetadata(
                    query_params={}, cli_args={}, app_config=_AppConfig()
                ),
                user_config={},
                virtual_file_storage=None,
                redirect_console_to_browser=False,
                log_level=30,
            ).success
            connect_mgmt.join()
            assert mgmt.poll(timeout=5000)
            cmd = decode_mgmt_command(mgmt.recv())
            assert isinstance(cmd, CreateKernelCmd)
            assert cmd.session_id == "s1"
        finally:
            peer.destroy(linger=0)
            host.shutdown()

    def test_stop_kernel_waits_for_backpressure_on_live_host(self) -> None:
        import threading

        import zmq

        from marimo._session.app_host.commands import (
            StopKernelCmd,
            decode_mgmt_command,
        )

        host, args = _host_without_peer()
        assert host._conn is not None
        peer: zmq.Context[zmq.Socket[bytes]] = zmq.Context()
        try:
            host._conn.mgmt.sndhwm = 1
            mgmt = peer.socket(zmq.PULL)
            mgmt.rcvhwm = 1
            _connect_peer(mgmt, args.mgmt_addr, args)
            assert host._conn.mgmt.poll(timeout=5000, flags=zmq.POLLOUT)
            # Fill until the queue stays full, so a non-blocking send would
            # drop the stop request.
            while host._conn.mgmt.poll(timeout=200, flags=zmq.POLLOUT):
                try:
                    while True:
                        host._conn.mgmt.send(b"filler", zmq.NOBLOCK)
                except zmq.Again:
                    pass

            started = threading.Event()
            stopped = threading.Event()

            def stop() -> None:
                started.set()
                host.stop_kernel("s1")
                stopped.set()

            threading.Thread(target=stop, daemon=True).start()
            assert started.wait(timeout=5)
            # Nothing drains the queue yet, so the stop must still be pending.
            assert not stopped.wait(timeout=0.2)
            while True:
                assert mgmt.poll(timeout=5000)
                data = mgmt.recv()
                if data != b"filler":
                    break
            assert decode_mgmt_command(data) == StopKernelCmd(session_id="s1")
            assert stopped.wait(timeout=5)
        finally:
            peer.destroy(linger=0)
            host.shutdown()

    def test_management_channel_survives_malformed_messages(self) -> None:
        import time

        from marimo._session.app_host.commands import (
            StopKernelCmd,
            encode_mgmt_command,
        )
        from marimo._session.app_host.host import AppHost

        app_host = AppHost("/tmp/test_app.py")
        try:
            app_host.start()
            assert app_host._conn is not None
            app_host._conn.mgmt.send(b"not-json")
            app_host._conn.mgmt.send(
                b'{"type":"StopKernelCmd","session_id":"\xff"}'
            )
            app_host._conn.mgmt.send(
                b'{"type":"StopKernelCmd","unknown":'
                + b"[" * 10_000
                + b"null"
                + b"]" * 10_000
                + b"}"
            )
            app_host._conn.mgmt.send(
                encode_mgmt_command(StopKernelCmd(session_id="unknown"))
            )
            time.sleep(0.3)
            assert app_host.is_alive()
        finally:
            app_host.shutdown()


@pytest.mark.requires("zmq")
class TestAppHostSandbox:
    def test_pool_sandbox_syncs_and_passes_plan(self) -> None:
        """When sandbox=True, the pool synchronizes the notebook's script
        environment and hands AppHost a launch plan for it."""
        from unittest.mock import MagicMock, patch

        from marimo._environments.environment import Environment
        from marimo._environments.overlay import RuntimeOverlay
        from marimo._session.app_host.pool import AppHostPool

        pool = AppHostPool(sandbox=True)

        mock_host = MagicMock()
        mock_host.is_alive.return_value = True
        handle = Environment(
            python="/env/bin/python", root="/env", action="created"
        )

        with (
            patch(
                "marimo._environments.backends.sync_notebook",
                return_value=handle,
            ) as mock_sync,
            patch(
                "marimo._session.app_host.pool.runtime_overlay",
                return_value=RuntimeOverlay(runtime="kernel-dep==1.0"),
            ),
            patch(
                "marimo._session.app_host.pool.AppHost",
                return_value=mock_host,
            ) as mock_host_cls,
        ):
            pool.get_or_create("/tmp/test_app.py")

            mock_sync.assert_called_once()
            plan = mock_host_cls.call_args[1]["plan"]
            # The marimo runtime rides the launch overlay.
            assert "kernel-dep==1.0" in plan.argv
            assert plan.argv[-3:] == (
                "--",
                "python",
                "-m",
            ) or plan.argv[-2:] == ("-m", "marimo._session.app_host.main")
            assert plan.env["VIRTUAL_ENV"] == "/env"

    def test_pool_no_sandbox_skips_sync(self) -> None:
        """When sandbox=False, the pool does not synchronize anything."""
        from unittest.mock import MagicMock, patch

        from marimo._session.app_host.pool import AppHostPool

        pool = AppHostPool(sandbox=False)

        mock_host = MagicMock()
        mock_host.is_alive.return_value = True

        with (
            patch(
                "marimo._environments.backends.sync_notebook",
            ) as mock_sync,
            patch(
                "marimo._session.app_host.pool.AppHost",
                return_value=mock_host,
            ) as mock_host_cls,
        ):
            pool.get_or_create("/tmp/test_app.py")

            mock_sync.assert_not_called()
            assert mock_host_cls.call_args[1].get("plan") is None

    def test_pool_missing_metadata_runs_from_this_interpreter(self) -> None:
        """A notebook without a metadata block has nothing to sandbox;
        it runs from the parent interpreter, which has marimo."""
        import sys
        from unittest.mock import MagicMock, patch

        from marimo._environments.uv import UvMissingScriptMetadataError
        from marimo._session.app_host.pool import AppHostPool

        pool = AppHostPool(sandbox=True)

        mock_host = MagicMock()
        mock_host.is_alive.return_value = True

        with (
            patch(
                "marimo._environments.backends.sync_notebook",
                side_effect=UvMissingScriptMetadataError(
                    ["uv"], 2, "", "no PEP 723 metadata"
                ),
            ),
            patch(
                "marimo._session.app_host.pool.AppHost",
                return_value=mock_host,
            ) as mock_host_cls,
        ):
            pool.get_or_create("/tmp/test_app.py")

            plan = mock_host_cls.call_args[1]["plan"]
            assert plan.argv[0] == sys.executable

    def test_pool_missing_pixi_metadata_runs_from_this_interpreter(
        self,
    ) -> None:
        import sys
        from unittest.mock import MagicMock, patch

        from marimo._environments.pixi import PixiMissingScriptMetadataError
        from marimo._session.app_host.pool import AppHostPool

        pool = AppHostPool(sandbox=True)
        mock_host = MagicMock()
        mock_host.is_alive.return_value = True

        with (
            patch(
                "marimo._environments.backends.sync_notebook",
                side_effect=PixiMissingScriptMetadataError(
                    ["pixi"], 1, "no PEP 723 metadata block"
                ),
            ),
            patch(
                "marimo._session.app_host.pool.AppHost",
                return_value=mock_host,
            ) as mock_host_cls,
        ):
            pool.get_or_create("/tmp/test_app.py")

        plan = mock_host_cls.call_args[1]["plan"]
        assert plan.argv[0] == sys.executable

    def test_pool_does_not_fall_back_after_other_pixi_failures(self) -> None:
        from unittest.mock import patch

        import pytest

        from marimo._environments.pixi import PixiCommandError
        from marimo._session.app_host.pool import AppHostPool
        from marimo._session.managers.ipc import KernelStartupError

        pool = AppHostPool(sandbox=True)
        error = PixiCommandError(["pixi"], 1, "solver failed")

        with (
            patch(
                "marimo._environments.backends.sync_notebook",
                side_effect=error,
            ),
            patch("marimo._session.app_host.pool.AppHost") as mock_host_cls,
            pytest.raises(KernelStartupError, match="solver failed"),
        ):
            pool.get_or_create("/tmp/test_app.py")

        mock_host_cls.assert_not_called()


@pytest.mark.requires("zmq")
class TestAppHostQueueManager:
    @pytest.mark.parametrize("closed", [False, True])
    def test_control_request_fails_when_host_is_unavailable(
        self, closed: bool
    ) -> None:
        from unittest.mock import Mock

        from marimo._runtime.commands import ExecuteScratchpadCommand
        from marimo._session.app_host.host import AppHost
        from marimo._session.managers.app_host import AppHostQueueManager

        host = AppHost("/tmp/test_app.py")
        queue_manager = AppHostQueueManager(host, "s1")
        if closed:
            host._conn = Mock()
            host.shutdown()

        with pytest.raises(RuntimeError, match="command queue is unavailable"):
            queue_manager.put_control_request(
                ExecuteScratchpadCommand(code="1")
            )

    def test_control_request_can_be_retried_after_send_fails(self) -> None:
        from unittest.mock import Mock, call

        import zmq

        from marimo._runtime.commands import ExecuteScratchpadCommand
        from marimo._session.app_host.commands import (
            Channel,
            encode_kernel_command,
        )
        from marimo._session.app_host.host import AppHost
        from marimo._session.managers.app_host import AppHostQueueManager

        host = AppHost("/tmp/test_app.py")
        conn = Mock()
        conn.cmd.send_multipart.side_effect = [zmq.Again(), None]
        host._conn = conn
        queue_manager = AppHostQueueManager(host, "s1")
        command = ExecuteScratchpadCommand(code="1")

        with pytest.raises(zmq.Again):
            queue_manager.put_control_request(command)

        queue_manager.put_control_request(command)
        send = call(
            [b"s1", Channel.CONTROL.value, encode_kernel_command(command)]
        )
        assert conn.cmd.send_multipart.call_args_list == [send, send]

    def test_stream_queue_is_regular_queue(self) -> None:
        """AppHostQueueManager's stream_queue is a regular queue.Queue."""
        import queue

        from marimo._session.app_host.host import AppHost
        from marimo._session.managers.app_host import AppHostQueueManager

        # No need to start a real subprocess — register_stream and
        # unregister_stream only use the in-memory dict from __init__.
        app_host = AppHost("/tmp/test_app.py")
        qm = AppHostQueueManager(app_host, "s1")
        assert isinstance(qm.stream_queue, queue.Queue)
        assert qm.win32_interrupt_queue is None

        # close_queues puts None sentinel for QueueDistributor
        qm.close_queues()
        assert qm.stream_queue.get_nowait() is None


@pytest.mark.requires("zmq")
class TestAppHostMultipleClients:
    async def test_create_session_uses_per_client_session_id(self) -> None:
        """SessionImpl.create() must pass the per-client session_id — not
        the shared initialization_id (file_key) — to the AppHost managers.

        Regression test: previously initialization_id was used as the
        multiplexing key, so two clients of the same notebook would share
        a key and the second register_stream call would overwrite the
        first's queue.
        """
        from unittest.mock import Mock, patch

        from marimo._config.config import DEFAULT_CONFIG
        from marimo._session.app_host import AppHostContext
        from marimo._session.app_host.host import AppHost
        from marimo._session.model import SessionMode
        from marimo._session.session import SessionImpl

        app_host = AppHost("/tmp/test_app.py")
        pool = Mock()
        pool.get_or_create.return_value = app_host

        file_key = "/tmp/test_app.py"

        with patch(
            "marimo._session.managers.app_host."
            "AppHostKernelManager.start_kernel"
        ):
            for sid in ("session-1", "session-2"):
                await SessionImpl.create(
                    startup=SessionStartup(),
                    initialization_id=file_key,
                    session_consumer=Mock(),
                    mode=SessionMode.RUN,
                    app_metadata=Mock(),
                    app_file_manager=Mock(
                        path="/tmp/test_app.py",
                        app=Mock(
                            cell_manager=Mock(cell_data=Mock(return_value=[]))
                        ),
                    ),
                    config_manager=Mock(
                        with_partial=Mock(
                            return_value=Mock(
                                get_config=Mock(return_value=DEFAULT_CONFIG)
                            )
                        )
                    ),
                    virtual_file_storage="shared_memory",
                    redirect_console_to_browser=False,
                    ttl_seconds=None,
                    auto_instantiate=False,
                    app_host_context=AppHostContext(pool=pool, session_id=sid),
                )

        # Both session IDs must be registered independently.
        with app_host._stream_lock:
            assert "session-1" in app_host._stream_receivers
            assert "session-2" in app_host._stream_receivers
            assert (
                app_host._stream_receivers["session-1"]
                is not app_host._stream_receivers["session-2"]
            )


@pytest.mark.requires("zmq")
class TestAppHostKernelManager:
    def test_satisfies_kernel_manager_protocol(self) -> None:
        """AppHostKernelManager has all required KernelManager attributes."""
        from unittest.mock import Mock

        from marimo._session.app_host.host import AppHost
        from marimo._session.managers.app_host import (
            AppHostKernelManager,
            AppHostQueueManager,
        )
        from marimo._session.model import SessionMode

        # No need to start a real subprocess — an unstarted AppHost
        # is sufficient to verify the protocol surface.
        app_host = AppHost("/tmp/test.py")
        qm = AppHostQueueManager(app_host, "s1")
        mgr = AppHostKernelManager(
            app_host=app_host,
            session_id="s1",
            queue_manager=qm,
            mode=SessionMode.RUN,
            configs={},
            app_metadata=Mock(),
            config_manager=Mock(),
            redirect_console_to_browser=True,
        )

        # Check protocol attributes exist
        assert mgr.kernel_task is None
        assert mgr.mode == SessionMode.RUN
        assert mgr.supports_scratchpad_cancellation is True
        assert mgr.pid is None  # no subprocess started
        assert mgr.profile_path is None
        assert not mgr.is_alive()  # no subprocess started

        # interrupt_kernel is a no-op
        mgr.interrupt_kernel()

        # kernel_connection raises
        with pytest.raises(NotImplementedError):
            _ = mgr.kernel_connection
