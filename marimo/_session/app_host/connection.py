# Copyright 2026 Marimo. All rights reserved.
"""ZMQ connection management for IPC between an app host and its process."""

from __future__ import annotations

import dataclasses
import os
import secrets
import tempfile
from typing import TYPE_CHECKING

from marimo._config.settings import GLOBAL_SETTINGS
from marimo._session.app_host.commands import AppHostArgs, CurveKeys

if TYPE_CHECKING:
    import zmq
    from zmq.auth.thread import ThreadAuthenticator

_TCP_BIND_ADDR = "tcp://127.0.0.1"
_CURVE_DOMAIN = "marimo-app-host"


class _CurveCredentials:
    def __init__(self, client_public_key: bytes) -> None:
        self._client_public_key = client_public_key

    def callback(self, domain: str, key: bytes) -> bool:
        del domain
        return secrets.compare_digest(key, self._client_public_key)


@dataclasses.dataclass
class AppHostConnection:
    """Manages all ZeroMQ sockets for an AppHost."""

    context: zmq.Context[zmq.Socket[bytes]]

    # PUSH — single frame: encode_mgmt_command(MgmtCommand)
    mgmt: zmq.Socket[bytes]
    # PULL — single frame: decode_mgmt_response(bytes) -> MgmtResponse
    response: zmq.Socket[bytes]

    # PUSH — 3-frame multipart: [session_id, channel, msgpack(payload)]
    cmd: zmq.Socket[bytes]
    # PULL — 2-frame multipart: [session_id, msgpack(KernelMessage | KernelExited)]
    stream: zmq.Socket[bytes]
    authenticator: ThreadAuthenticator | None = None
    ipc_dir: tempfile.TemporaryDirectory[str] | None = None

    @classmethod
    def create(
        cls, file_path: str, log_level: int | None = None
    ) -> tuple[AppHostConnection, AppHostArgs]:
        """Bind all sockets, return connection and args for subprocess."""
        import zmq

        if log_level is None:
            log_level = GLOBAL_SETTINGS.LOG_LEVEL

        context = zmq.Context()
        authenticator: ThreadAuthenticator | None = None
        ipc_dir: tempfile.TemporaryDirectory[str] | None = None
        curve_keys: CurveKeys | None = None
        try:
            mgmt = context.socket(zmq.PUSH)
            response = context.socket(zmq.PULL)
            cmd = context.socket(zmq.PUSH)
            stream = context.socket(zmq.PULL)
            sockets = (mgmt, response, cmd, stream)

            if os.name != "nt" and zmq.has("ipc"):
                ipc_dir = tempfile.TemporaryDirectory(
                    prefix="marimo-", dir="/tmp"
                )
                os.chmod(ipc_dir.name, 0o700)
                addresses = []
                for socket, name in zip(
                    sockets,
                    ("mgmt", "response", "cmd", "stream"),
                    strict=True,
                ):
                    path = os.path.join(ipc_dir.name, name)
                    address = f"ipc://{path}"
                    socket.bind(address)
                    os.chmod(path, 0o600)
                    addresses.append(address)
            else:
                if not zmq.has("curve"):
                    raise RuntimeError(
                        "App host IPC requires Unix sockets or ZMQ CURVE"
                    )

                from zmq.auth.thread import ThreadAuthenticator

                server_public, server_secret = zmq.curve_keypair()
                client_public, client_secret = zmq.curve_keypair()
                authenticator = ThreadAuthenticator(context)
                authenticator.start()
                authenticator.allow("127.0.0.1")
                authenticator.configure_curve_callback(
                    domain=_CURVE_DOMAIN,
                    credentials_provider=_CurveCredentials(client_public),
                )

                for socket in sockets:
                    socket.curve_publickey = server_public
                    socket.curve_secretkey = server_secret
                    socket.curve_server = True
                    socket.zap_domain = _CURVE_DOMAIN.encode()

                addresses = [
                    f"{_TCP_BIND_ADDR}:{socket.bind_to_random_port(_TCP_BIND_ADDR)}"
                    for socket in sockets
                ]
                curve_keys = CurveKeys(
                    server_public=server_public,
                    client_public=client_public,
                    client_secret=client_secret,
                )
        except Exception:
            if authenticator is not None:
                authenticator.stop()
            context.destroy(linger=0)
            if ipc_dir is not None:
                ipc_dir.cleanup()
            raise

        conn = cls(
            context=context,
            mgmt=mgmt,
            response=response,
            cmd=cmd,
            stream=stream,
            authenticator=authenticator,
            ipc_dir=ipc_dir,
        )

        args = AppHostArgs(
            mgmt_addr=addresses[0],
            response_addr=addresses[1],
            cmd_addr=addresses[2],
            stream_addr=addresses[3],
            file_path=file_path,
            log_level=log_level,
            parent_pid=os.getpid(),
            curve_keys=curve_keys,
        )

        return conn, args

    def close(self) -> None:
        """Close all sockets and destroy context."""
        self.mgmt.close(linger=0)
        self.response.close(linger=0)
        self.cmd.close(linger=0)
        self.stream.close(linger=0)
        if self.authenticator is not None:
            self.authenticator.stop()
        self.context.destroy(linger=0)
        if self.ipc_dir is not None:
            self.ipc_dir.cleanup()
