# Copyright 2026 Marimo. All rights reserved.
"""Send a host operation over HTTP and decode its result.

The operation declares which replies become `Ok` or `Err`. Any other
reply raises a `ClientError`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, TypeVar, cast, get_args
from urllib.parse import quote, urlencode, urlsplit

import msgspec

from marimo._client.transport import HTTP_ERRORS, Request, Response, Transport
from marimo._core import protocol
from marimo._core.protocol import api
from marimo._core.result import Err, Ok, Result

if TYPE_CHECKING:
    from contextlib import AbstractAsyncContextManager


class ClientError(Exception):
    """Base class for failures outside an operation's `Result`."""


class TransportError(ClientError):
    """Communication failed. The host may already have accepted the request."""


class ProtocolError(ClientError):
    """The host sent a response that violates the protocol."""


class UnexpectedProblemError(ClientError):
    """The host reported a problem the operation does not declare.

    Inspect `problem` for details. Unrecognized problem types appear
    as `protocol.UnknownProblem`.
    """

    def __init__(
        self, problem: protocol.Problem | protocol.UnknownProblem
    ) -> None:
        self.problem = problem
        super().__init__(f"{problem.status} {problem.title}")


def path_segment(value: str) -> str:
    """Encode an opaque ID without letting it change the request path."""
    if value in {"", ".", ".."}:
        raise ValueError("Expected a nonempty ID other than '.' or '..'")
    return quote(value, safe="")


_PROBLEM_TYPES = {
    cls.__struct_config__.tag
    for cls in get_args(get_args(protocol.Problem)[0])
}


def decode_problem(response: Response) -> protocol.Problem:
    """Check the common fields even when a known problem supplies defaults."""
    if (
        not 400 <= response.status < 600
        or response.media_type != "application/problem+json"
    ):
        raise ProtocolError(f"Unexpected HTTP response ({response.status})")
    try:
        common = msgspec.json.decode(
            response.content, type=protocol.UnknownProblem
        )
        if common.status != response.status:
            raise ProtocolError("Problem status differs from HTTP status")
        if common.type not in _PROBLEM_TYPES:
            raise UnexpectedProblemError(common)
        problem: protocol.Problem = msgspec.json.decode(
            response.content, type=protocol.Problem
        )
        return problem
    except msgspec.DecodeError as exc:
        raise ProtocolError("Invalid problem response") from exc


_CallT = TypeVar("_CallT", bound=api.Call)
_ResultT = TypeVar("_ResultT", bound=Result[object, protocol.Problem])


class _Endpoint(Protocol[_CallT, _ResultT]):
    ID: str
    METHOD: str
    PATH: str
    RESPONSES: api.Responses[_CallT, _ResultT]


class HttpSender:
    """Encode the parts of each call and decode the declared response body."""

    def __init__(self, url: str, token: str, transport: Transport) -> None:
        self.base = urlsplit(url)
        if (
            self.base.scheme not in {"http", "https"}
            or not self.base.hostname
            or self.base.username is not None
            or self.base.fragment
            or self.base.port == 0
        ):
            raise ValueError(
                "Expected an HTTP(S) API URL without credentials or a fragment"
            )
        self._token = token
        self._transport = transport
        self.closed = False

    def open(
        self,
        method: str,
        path: str,
        headers: dict[str, str],
        *,
        body: bytes | None = None,
        params: dict[str, str] | None = None,
    ) -> AbstractAsyncContextManager[Response]:
        if self.closed:
            raise RuntimeError("The host client is closed")
        query = "&".join(
            filter(None, (self.base.query, urlencode(params or {})))
        )
        url = self.base._replace(
            path=self.base.path.rstrip("/") + path, query=query
        )
        headers["Authorization"] = f"Bearer {self._token}"
        return self._transport(Request(method, url, headers, body))

    async def send(
        self, operation: _Endpoint[_CallT, _ResultT], call: _CallT
    ) -> _ResultT:
        path = operation.PATH
        if hasattr(call, "params"):
            params: dict[str, str] = msgspec.to_builtins(call.params)
            path = path.format_map(
                {k: path_segment(v) for k, v in params.items()}
            )
        fields: dict[str, str | None] = msgspec.to_builtins(call.headers)
        headers = {k: v for k, v in fields.items() if v is not None}
        content = None
        if hasattr(call, "body"):
            headers["Content-Type"] = "application/json"
            content = msgspec.json.encode(call.body)
        try:
            async with self.open(
                operation.METHOD, path, headers, body=content
            ) as response:
                return self._decode(operation, response)
        except HTTP_ERRORS as exc:
            raise TransportError(f"Could not complete {operation.ID}") from exc

    @staticmethod
    def _decode(
        operation: _Endpoint[_CallT, _ResultT], response: Response
    ) -> _ResultT:
        replies = operation.RESPONSES
        status = response.status
        outcome: Result[object, protocol.Problem]
        if status not in replies.success:
            problem = decode_problem(response)
            if not isinstance(problem, replies.problems):
                raise UnexpectedProblemError(problem)
            outcome = Err(problem)
        else:
            schema = replies.success[status]
            body: msgspec.Struct | None = None
            if schema is None:
                if response.content:
                    raise ProtocolError(
                        f"Expected an empty response to {operation.ID}"
                    )
            else:
                if response.media_type != "application/json":
                    raise ProtocolError(
                        f"Expected JSON in response to {operation.ID}"
                    )
                try:
                    body = msgspec.json.decode(response.content, type=schema)
                except msgspec.DecodeError as exc:
                    raise ProtocolError(
                        f"Invalid response to {operation.ID}"
                    ) from exc
            outcome = Ok((status, body) if len(replies.success) > 1 else body)

        # The generator derives both the schemas above and the result type
        # from the same endpoint. The type checker cannot see that link.
        return cast(_ResultT, outcome)
