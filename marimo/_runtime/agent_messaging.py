# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, field
from http.client import HTTPConnection
from urllib.parse import quote, urlsplit
from uuid import uuid4

import msgspec

from marimo._messaging.messages import AGENT_MESSAGE_V1, AgentMessage
from marimo._server.host import HOST_API_PATH
from marimo._types.ids import StableSessionId
from marimo._utils.requests import RequestError

_TIMEOUT_SECONDS = 30.0


class _SessionInfo(msgspec.Struct):
    session_id: StableSessionId
    notebook_id: str | None


@dataclass(frozen=True)
class AgentConnection:
    url: str
    session_id: StableSessionId
    auth_token: str = field(repr=False)
    server_token: str = field(repr=False)

    def publish(self, message: AgentMessage) -> str:
        url = urlsplit(self.url)
        if url.scheme != "http" or url.hostname is None:
            raise ValueError("Invalid editor URL for agent messaging.")
        headers: dict[str, str] = {}
        if self.auth_token:
            headers["Authorization"] = f"Bearer {self.auth_token}"
        # Editor credentials must go directly to the configured server.
        with closing(
            HTTPConnection(url.hostname, url.port, timeout=_TIMEOUT_SECONDS)
        ) as connection:
            notebook_id = self._notebook_id(connection, url.path, headers)
            message_id = str(uuid4())
            connection.request(
                "POST",
                f"{url.path}{HOST_API_PATH}/notebooks/{quote(notebook_id, safe='')}/emit",
                body=msgspec.json.encode(
                    {"type": AGENT_MESSAGE_V1, "data": message}
                ),
                headers={
                    **headers,
                    "Content-Type": "application/json",
                    "Idempotency-Key": message_id,
                    "Marimo-Server-Token": self.server_token,
                },
            )
            with connection.getresponse() as response:
                if response.status != 204:
                    raise RequestError(
                        f"Emit failed: HTTP {response.status} {response.reason}"
                    )
        return message_id

    def _notebook_id(
        self,
        connection: HTTPConnection,
        base_path: str,
        headers: dict[str, str],
    ) -> str:
        connection.request(
            "GET",
            f"{base_path}/api/sessions",
            headers=headers,
        )
        with connection.getresponse() as response:
            if response.status != 200:
                raise RequestError(
                    f"Session lookup failed: HTTP {response.status} {response.reason}"
                )
            sessions = msgspec.json.decode(
                response.read(), type=dict[str, _SessionInfo]
            )
        for session in sessions.values():
            if session.session_id == self.session_id and session.notebook_id:
                return session.notebook_id
        raise RuntimeError("This session has no host notebook.")
