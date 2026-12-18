# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from contextlib import nullcontext

import msgspec
import pytest

from marimo._client import (
    Err,
    HostClient,
    ProtocolError,
    TransportError,
    UnexpectedProblemError,
    protocol,
)
from marimo._client.transport import Request, Response


async def test_run_preserves_the_base_url_and_cell_revisions() -> None:
    def handle(request: Request) -> nullcontext[Response]:
        assert (
            request.url.geturl()
            == "https://example.org/base/api/marimo/v1/notebooks/a%2Fb/runtime/runs?key=v"
        )
        assert request.body is not None
        assert msgspec.json.decode(request.body) == {
            "cells": [{"id": "c1"}, {"id": "c2", "etag": "v2"}]
        }
        return nullcontext(
            Response(
                409,
                "application/problem+json; charset=utf-8",
                content=msgspec.json.encode(protocol.NoRuntimeProblem()),
            )
        )

    async with HostClient.connect(
        "https://example.org/base/api/marimo/v1/?key=v",
        token="secret",
        transport=handle,
    ) as host:
        notebook = host.notebook("a/b")
        cell = protocol.RequestedCell(
            protocol.CellId("c2"), protocol.Etag("v2")
        )
        result = await notebook.run(["c1", cell])
        assert result == Err(protocol.NoRuntimeProblem())
        with pytest.raises(ValueError):
            await host.notebook("..").start()


@pytest.mark.parametrize(
    "response",
    [
        Response(202, "application/json", b'{"id":"missing fields"}'),
        Response(307, ""),
        Response(
            409,
            "application/problem+json",
            b'{"type":"urn:marimo:problem:conflict","status":409}',
        ),
        Response(
            409,
            "application/problem+json",
            msgspec.json.encode(protocol.NotFoundProblem()),
        ),
    ],
)
async def test_invalid_reply(response: Response) -> None:
    host = HostClient.connect(
        "https://example.org",
        token="secret",
        transport=lambda _: nullcontext(response),
    )
    with pytest.raises(ProtocolError):
        await host.notebook("n1").execute("1")


async def test_unknown_problem_retains_its_uri() -> None:
    response = Response(
        409,
        "application/problem+json",
        b'{"type":"urn:example:new","status":409,"title":"New"}',
    )
    host = HostClient.connect(
        "https://example.org",
        token="secret",
        transport=lambda _: nullcontext(response),
    )
    with pytest.raises(UnexpectedProblemError) as exc:
        await host.notebook("n1").execute("1")
    assert exc.value.problem == protocol.UnknownProblem(
        status=409, title="New", type="urn:example:new"
    )


async def test_transport_failure_preserves_cause() -> None:
    def offline(_request: Request) -> nullcontext[Response]:
        raise ConnectionRefusedError("offline")

    host = HostClient.connect(
        "https://example.org", token="secret", transport=offline
    )
    with pytest.raises(TransportError) as exc:
        await host.notebook("n1").interrupt()
    assert isinstance(exc.value.__cause__, ConnectionRefusedError)
