# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import os
import stat
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from marimo._session.app_host.commands import AppHostArgs
from marimo._session.app_host.connection import AppHostConnection


@pytest.mark.requires("zmq")
class TestAppHostConnectionSecurity:
    @pytest.mark.parametrize("mask", [0, 0o777])
    def test_ipc_permissions_ignore_process_umask(self, mask: int) -> None:
        import zmq

        if os.name == "nt" or not zmq.has("ipc"):
            pytest.skip("Unix sockets are unavailable")

        previous_mask = os.umask(mask)
        try:
            conn, args = AppHostConnection.create("/tmp/test.py")
        finally:
            os.umask(previous_mask)

        directory = os.path.dirname(args.mgmt_addr.removeprefix("ipc://"))
        try:
            assert stat.S_IMODE(os.stat(directory).st_mode) == 0o700
            for address in (
                args.mgmt_addr,
                args.response_addr,
                args.cmd_addr,
                args.stream_addr,
            ):
                path = address.removeprefix("ipc://")
                assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        finally:
            conn.close()

    def test_uses_owner_only_ipc_sockets(self) -> None:
        import zmq

        if os.name == "nt" or not zmq.has("ipc"):
            pytest.skip("Unix sockets are unavailable")

        conn, args = AppHostConnection.create("/tmp/test.py")
        addresses = (
            args.mgmt_addr,
            args.response_addr,
            args.cmd_addr,
            args.stream_addr,
        )
        directory = os.path.dirname(addresses[0].removeprefix("ipc://"))
        try:
            assert args.curve_keys is None
            assert stat.S_IMODE(os.stat(directory).st_mode) == 0o700
            for address in addresses:
                assert address.startswith("ipc://")
                path = address.removeprefix("ipc://")
                assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
        finally:
            conn.close()

        assert not os.path.exists(directory)

    def test_tcp_fallback_authenticates_client_key(self) -> None:
        import zmq
        from zmq.utils.monitor import recv_monitor_message

        if not zmq.has("curve"):
            pytest.skip("ZMQ CURVE is unavailable")

        real_has = zmq.has
        with patch.object(
            zmq,
            "has",
            side_effect=lambda feature: (
                False if feature == "ipc" else real_has(feature)
            ),
        ):
            conn, args = AppHostConnection.create("/tmp/test.py")

        context = zmq.Context()
        unauthenticated = context.socket(zmq.PUSH)
        wrong_key = context.socket(zmq.PUSH)
        authenticated = context.socket(zmq.PUSH)
        try:
            assert args.curve_keys is not None
            for socket in (conn.mgmt, conn.response, conn.cmd, conn.stream):
                assert socket.getsockopt(zmq.CURVE_SERVER) == 1

            wrong_key.curve_serverkey = args.curve_keys.server_public
            wrong_key.curve_publickey, wrong_key.curve_secretkey = (
                zmq.curve_keypair()
            )
            authenticated.curve_serverkey = args.curve_keys.server_public
            authenticated.curve_publickey = args.curve_keys.client_public
            authenticated.curve_secretkey = args.curve_keys.client_secret
            authenticated.sndtimeo = 3000
            # One handshake per client keeps the events in order.
            for client in (unauthenticated, wrong_key, authenticated):
                client.reconnect_ivl = -1

            handshake_events = (
                zmq.EVENT_HANDSHAKE_FAILED_NO_DETAIL
                | zmq.EVENT_HANDSHAKE_FAILED_PROTOCOL
                | zmq.EVENT_HANDSHAKE_FAILED_AUTH
                | zmq.EVENT_HANDSHAKE_SUCCEEDED
            )
            with (
                conn.stream.get_monitor_socket(
                    events=handshake_events
                ) as monitor,
                unauthenticated.get_monitor_socket(
                    events=handshake_events
                ) as plaintext_monitor,
            ):
                unauthenticated.connect(args.stream_addr)
                assert monitor.poll(timeout=3000)
                assert plaintext_monitor.poll(timeout=3000)
                plaintext_events = (
                    recv_monitor_message(monitor),
                    recv_monitor_message(plaintext_monitor),
                )
                # Either peer can detect the mismatch and close the connection
                # before the other finishes reading its greeting.
                assert {event["event"] for event in plaintext_events} <= {
                    zmq.EVENT_HANDSHAKE_FAILED_NO_DETAIL,
                    zmq.EVENT_HANDSHAKE_FAILED_PROTOCOL,
                }
                assert any(
                    event["event"] == zmq.EVENT_HANDSHAKE_FAILED_PROTOCOL
                    and event["value"]
                    == zmq.PROTOCOL_ERROR_ZMTP_MECHANISM_MISMATCH
                    for event in plaintext_events
                )

                for client, expected in (
                    (wrong_key, zmq.EVENT_HANDSHAKE_FAILED_AUTH),
                    (authenticated, zmq.EVENT_HANDSHAKE_SUCCEEDED),
                ):
                    client.connect(args.stream_addr)
                    assert monitor.poll(timeout=3000)
                    assert recv_monitor_message(monitor)["event"] == expected

            authenticated.send(b"authenticated")
            assert conn.stream.poll(timeout=3000)
            assert conn.stream.recv() == b"authenticated"
        finally:
            unauthenticated.close(linger=0)
            wrong_key.close(linger=0)
            authenticated.close(linger=0)
            context.destroy(linger=0)
            conn.close()

    def test_curve_authentication_covers_every_socket(self) -> None:
        import zmq

        if not zmq.has("curve"):
            pytest.skip("ZMQ CURVE is unavailable")

        real_has = zmq.has
        with patch.object(
            zmq,
            "has",
            side_effect=lambda feature: (
                False if feature == "ipc" else real_has(feature)
            ),
        ):
            conn, args = AppHostConnection.create("/tmp/test.py")

        assert args.curve_keys is not None
        channels = (
            (conn.mgmt, args.mgmt_addr, zmq.PULL, False),
            (conn.response, args.response_addr, zmq.PUSH, True),
            (conn.cmd, args.cmd_addr, zmq.PULL, False),
            (conn.stream, args.stream_addr, zmq.PUSH, True),
        )
        context = zmq.Context()
        try:
            for index, (
                server,
                address,
                socket_type,
                client_sends,
            ) in enumerate(channels):
                wrong = context.socket(socket_type)
                authenticated = context.socket(socket_type)
                wrong.curve_serverkey = args.curve_keys.server_public
                wrong.curve_publickey, wrong.curve_secretkey = (
                    zmq.curve_keypair()
                )
                authenticated.curve_serverkey = args.curve_keys.server_public
                authenticated.curve_publickey = args.curve_keys.client_public
                authenticated.curve_secretkey = args.curve_keys.client_secret
                wrong.connect(address)
                authenticated.connect(address)
                token = f"authenticated-{index}".encode()
                try:
                    if client_sends:
                        wrong.send(b"wrong-key")
                        authenticated.send(token)
                        assert server.poll(timeout=3000)
                        assert server.recv() == token
                        assert not server.poll(timeout=300)
                    else:
                        assert server.poll(timeout=3000, flags=zmq.POLLOUT)
                        server.send(token)
                        assert authenticated.poll(timeout=3000)
                        assert authenticated.recv() == token
                        assert not wrong.poll(timeout=300)
                finally:
                    wrong.close(linger=0)
                    authenticated.close(linger=0)
        finally:
            context.destroy(linger=0)
            conn.close()

    def test_tcp_fallback_fails_closed_without_curve(self) -> None:
        import zmq

        with (
            patch.object(zmq, "has", return_value=False),
            pytest.raises(
                RuntimeError,
                match="requires Unix sockets or ZMQ CURVE",
            ),
        ):
            AppHostConnection.create("/tmp/test.py")

    def test_curve_keys_are_isolated_per_run(self) -> None:
        import zmq

        if not zmq.has("curve"):
            pytest.skip("ZMQ CURVE is unavailable")

        real_has = zmq.has
        with patch.object(
            zmq,
            "has",
            side_effect=lambda feature: (
                False if feature == "ipc" else real_has(feature)
            ),
        ):
            first, first_args = AppHostConnection.create("/tmp/first.py")
            second, second_args = AppHostConnection.create("/tmp/second.py")

        context = zmq.Context()
        cross_run = context.socket(zmq.PUSH)
        authorized = context.socket(zmq.PUSH)
        try:
            assert first_args.curve_keys is not None
            assert second_args.curve_keys is not None
            assert first_args.curve_keys != second_args.curve_keys

            cross_run.curve_serverkey = second_args.curve_keys.server_public
            cross_run.curve_publickey = first_args.curve_keys.client_public
            cross_run.curve_secretkey = first_args.curve_keys.client_secret
            cross_run.connect(second_args.stream_addr)
            cross_run.send(b"cross-run")
            assert not second.stream.poll(timeout=300)

            authorized.curve_serverkey = second_args.curve_keys.server_public
            authorized.curve_publickey = second_args.curve_keys.client_public
            authorized.curve_secretkey = second_args.curve_keys.client_secret
            authorized.connect(second_args.stream_addr)
            authorized.send(b"authorized")
            assert second.stream.poll(timeout=3000)
            assert second.stream.recv() == b"authorized"
        finally:
            cross_run.close(linger=0)
            authorized.close(linger=0)
            context.destroy(linger=0)
            first.close()
            second.close()

    def test_concurrent_tcp_connections_have_unique_credentials(self) -> None:
        import zmq

        if not zmq.has("curve"):
            pytest.skip("ZMQ CURVE is unavailable")

        real_has = zmq.has

        def create(index: int) -> tuple[AppHostConnection, AppHostArgs]:
            return AppHostConnection.create(f"/tmp/app-{index}.py")

        with patch.object(
            zmq,
            "has",
            side_effect=lambda feature: (
                False if feature == "ipc" else real_has(feature)
            ),
        ):
            with ThreadPoolExecutor(max_workers=8) as executor:
                connections = list(executor.map(create, range(8)))

        try:
            keys = [args.curve_keys for _, args in connections]
            assert all(key is not None for key in keys)
            assert len({repr(key) for key in keys}) == len(keys)
            endpoints = {
                endpoint
                for _, args in connections
                for endpoint in (
                    args.mgmt_addr,
                    args.response_addr,
                    args.cmd_addr,
                    args.stream_addr,
                )
            }
            assert len(endpoints) == 32
        finally:
            for connection, _ in connections:
                connection.close()

    def test_ipc_creation_failure_removes_private_directory(self) -> None:
        import zmq

        if os.name == "nt" or not zmq.has("ipc"):
            pytest.skip("Unix sockets are unavailable")

        real_chmod = os.chmod
        directory: str | None = None

        def fail_socket_chmod(path: str, mode: int) -> None:
            nonlocal directory
            if mode == 0o600:
                directory = os.path.dirname(path)
                raise OSError("permission failure")
            real_chmod(path, mode)

        with (
            patch(
                "marimo._session.app_host.connection.os.chmod",
                side_effect=fail_socket_chmod,
            ),
            pytest.raises(OSError, match="permission failure"),
        ):
            AppHostConnection.create("/tmp/test.py")

        assert directory is not None
        assert not os.path.exists(directory)

    def test_different_local_user_cannot_reach_ipc_socket(self) -> None:
        import subprocess
        import sys

        import zmq

        if os.name == "nt" or not zmq.has("ipc"):
            pytest.skip("Unix sockets are unavailable")
        if os.geteuid() != 0:
            pytest.skip("Requires root to exercise a second local user")

        import pwd

        nobody = pwd.getpwnam("nobody")
        conn, args = AppHostConnection.create("/tmp/test.py")
        directory = os.path.dirname(args.stream_addr.removeprefix("ipc://"))
        program = (
            "import os, sys, zmq\n"
            "os.setgroups([])\n"
            "os.setgid(int(sys.argv[1]))\n"
            "os.setuid(int(sys.argv[2]))\n"
            "try:\n"
            "    os.listdir(sys.argv[3])\n"
            "except PermissionError:\n"
            "    pass\n"
            "else:\n"
            "    raise SystemExit(2)\n"
            "context = zmq.Context()\n"
            "socket = context.socket(zmq.PUSH)\n"
            "socket.setsockopt(zmq.LINGER, 500)\n"
            "socket.connect(sys.argv[4])\n"
            "socket.send(b'unauthorized')\n"
            "socket.close()\n"
            "context.term()\n"
        )
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    program,
                    str(nobody.pw_gid),
                    str(nobody.pw_uid),
                    directory,
                    args.stream_addr,
                ],
                check=False,
                timeout=10,
            )
            assert result.returncode == 0
            assert not conn.stream.poll(timeout=500)

            context = zmq.Context()
            authorized = context.socket(zmq.PUSH)
            try:
                authorized.connect(args.stream_addr)
                authorized.send(b"authorized")
                assert conn.stream.poll(timeout=3000)
                assert conn.stream.recv() == b"authorized"
            finally:
                authorized.close(linger=0)
                context.destroy(linger=0)
        finally:
            conn.close()

    def test_concurrent_ipc_connections_are_unique_and_cleaned_up(
        self,
    ) -> None:
        import zmq

        if os.name == "nt" or not zmq.has("ipc"):
            pytest.skip("Unix sockets are unavailable")

        def create(index: int) -> tuple[AppHostConnection, AppHostArgs]:
            return AppHostConnection.create(f"/tmp/app-{index}.py")

        with ThreadPoolExecutor(max_workers=8) as executor:
            connections = list(executor.map(create, range(16)))

        directories: set[str] = set()
        endpoints: set[str] = set()
        try:
            for _, args in connections:
                addresses = (
                    args.mgmt_addr,
                    args.response_addr,
                    args.cmd_addr,
                    args.stream_addr,
                )
                assert endpoints.isdisjoint(addresses)
                endpoints.update(addresses)
                directory = os.path.dirname(
                    addresses[0].removeprefix("ipc://")
                )
                directories.add(directory)
                assert stat.S_IMODE(os.stat(directory).st_mode) == 0o700
            assert len(directories) == 16
            assert len(endpoints) == 64
        finally:
            for connection, _ in connections:
                connection.close()

        assert all(not os.path.exists(path) for path in directories)
