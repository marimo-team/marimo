# Copyright 2026 Marimo. All rights reserved.
"""Wire validation and HTTP/SSE probes, independent of host implementations."""

from __future__ import annotations

import asyncio
import json
import subprocess
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from jsonschema import Draft202012Validator, FormatChecker

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    import httpx

ROOT = Path(__file__).resolve().parent.parent
OPENAPI = (
    ROOT.parents[1] / "packages" / "host-protocol" / "scripts" / "openapi.ts"
)


def openapi(*, experimental: bool = False) -> dict[str, Any]:
    """Ask the host protocol package for its OpenAPI document."""
    printed = subprocess.run(
        ["node", str(OPENAPI), *(["--experimental"] if experimental else [])],
        check=True,
        capture_output=True,
    )
    document: dict[str, Any] = json.loads(printed.stdout)
    return document


SPEC = openapi()
KINDS = (
    "host",
    "project",
    "notebook",
    "document",
    "cell",
    "runtime",
    "attachment",
    "run",
    "execution",
    "output",
    "console",
    "input",
    "variable",
)
SCHEMAS = SPEC["components"]["schemas"]
REMOVAL_EVENTS = {
    name
    for member in SCHEMAS["Event"]["anyOf"]
    for name in SCHEMAS[member["$ref"].rsplit("/", 1)[1]]["properties"][
        "event"
    ]["enum"]
    if name.endswith(".removed")
}


def validate(name: str, value: Any) -> None:
    schema = {
        "$ref": f"#/components/schemas/{name}",
        "components": SPEC["components"],
    }
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(
        value
    )


@dataclass
class Frame:
    event: str = "message"
    data: str = ""
    id: str | None = None
    comment: str | None = None

    def message(self) -> dict[str, Any]:
        value = json.loads(self.data)
        if self.event in ("ready", "reset"):
            assert value == {}, f"{self.event} must carry an empty object"
        elif self.event in KINDS:
            validate(f"{self.event.title()}Message", value)
        elif self.event in REMOVAL_EVENTS:
            kind = self.event.removesuffix(".removed")
            validate(f"{kind.title()}RemovedMessage", value)
        return value


async def frames(lines: AsyncIterator[str]) -> AsyncIterator[Frame]:
    """Read SSE fields without inheriting ids across snapshot frames."""
    frame = Frame()
    data: list[str] = []
    async for line in lines:
        if not line:
            if data:
                frame.data = "\n".join(data)
                yield frame
            frame, data = Frame(), []
        elif line.startswith(":"):
            yield Frame(comment=line[1:].removeprefix(" "))
        else:
            field, separator, value = line.partition(":")
            value = value.removeprefix(" ") if separator else ""
            if field == "data":
                data.append(value)
            elif field == "event":
                frame.event = value or "message"
            elif field == "id" and "\0" not in value:
                frame.id = value


class Watch:
    def __init__(self, source: AsyncIterator[Frame], timeout: float):
        self.source = source
        self.timeout = timeout

    async def until(self, predicate: Callable[[Frame], bool]) -> list[Frame]:
        result: list[Frame] = []
        async with asyncio.timeout(self.timeout):
            async for frame in self.source:
                if frame.comment is None and (
                    frame.event in KINDS
                    or frame.event in ("ready", "reset")
                    or frame.event in REMOVAL_EVENTS
                ):
                    frame.message()
                result.append(frame)
                if predicate(frame):
                    return result
        raise AssertionError("stream ended before the expected event")

    async def ready(self) -> list[Frame]:
        return await self.until(lambda frame: frame.event == "ready")


class Host:
    def __init__(self, client: httpx.AsyncClient, timeout: float):
        self.client = client
        self.timeout = timeout

    async def request(
        self, method: str, path: str, *, key: str | None = None, **kwargs: Any
    ) -> httpx.Response:
        headers = {"Idempotency-Key": key if key is not None else uuid4().hex}
        headers.update(kwargs.pop("headers", {}))
        async with asyncio.timeout(self.timeout):
            return await self.client.request(
                method, path.lstrip("/"), headers=headers, **kwargs
            )

    @asynccontextmanager
    async def watch(
        self, path: str = "/events", **kwargs: Any
    ) -> AsyncIterator[Watch]:
        # Bound response headers as well as each subsequent wait for events.
        context = self.client.stream("GET", path.lstrip("/"), **kwargs)
        async with asyncio.timeout(self.timeout):
            response = await context.__aenter__()
        try:
            assert response.status_code == 200
            assert (
                response.headers["content-type"].split(";")[0].strip().lower()
                == "text/event-stream"
            )
            assert "access-control-allow-origin" not in response.headers
            yield Watch(frames(response.aiter_lines()), self.timeout)
        finally:
            await context.__aexit__(None, None, None)

    async def snapshot(
        self, path: str = "/events", **kwargs: Any
    ) -> list[Frame]:
        async with self.watch(path, **kwargs) as watch:
            return await watch.ready()


def accepted(response: httpx.Response, status: int, schema: str) -> Any:
    assert response.status_code == status, response.text
    assert (
        response.headers["content-type"].split(";")[0].strip().lower()
        == "application/json"
    )
    value = response.json()
    validate(schema, value)
    return value


def problem(response: httpx.Response, status: int, kind: str) -> Any:
    assert response.status_code == status, response.text
    assert (
        response.headers["content-type"].split(";")[0].strip().lower()
        == "application/problem+json"
    )
    value = response.json()
    validate("Problem", value)
    assert value["status"] == status
    assert value["type"] == f"urn:marimo:problem:{kind}"
    return value


def objects(snapshot: list[Frame], kind: str) -> list[dict[str, Any]]:
    return [frame.message()[kind] for frame in snapshot if frame.event == kind]


def ended(frame: Frame) -> bool:
    """Whether the frame reports a runtime that has ended."""
    return (
        frame.event == "runtime"
        and frame.message()["runtime"]["state"]["status"] == "ended"
    )


def check_execution_item_owners(snapshot: list[Frame]) -> None:
    """Check a fresh snapshot that selected executions and their items."""
    executions = {record["id"] for record in objects(snapshot, "execution")}
    for frame in snapshot:
        if frame.event in ("output", "console", "input", "variable"):
            item = frame.message()[frame.event]
            assert item["execution_id"] in executions, (
                f"{frame.event} {item['id']} has missing execution "
                f"{item['execution_id']} at ready"
            )


def document_state(
    snapshot: list[Frame],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Check a snapshot's cell membership and versions at ready."""
    cells: dict[str, Any] = {}
    document = None
    for frame in snapshot:
        if frame.event == "cell":
            cell = frame.message()["cell"]
            assert cell["id"] not in cells, "duplicate cell in snapshot"
            cells[cell["id"]] = cell
        elif frame.event == "document":
            assert document is None, "duplicate document in snapshot"
            document = frame.message()["document"]
    assert document is not None, "snapshot has no document"
    assert sorted(document["order"]) == sorted(cells)
    for cell in cells.values():
        assert cell["notebook_id"] == document["notebook_id"]
        assert isinstance(cell["code_fingerprint"], str)
        assert cell["code_fingerprint"]
    assert document["version"] >= 1
    for cell in cells.values():
        assert 1 <= cell["version"] <= document["version"]
    return document, cells
