# Copyright 2026 Marimo. All rights reserved.
# AUTO-GENERATED FILE — DO NOT EDIT.
# Regenerate with `make host-protocol-codegen`.
# ruff: noqa: TC003 - msgspec resolves annotations at runtime
"""Python bindings for the `marimo.breakpoints` notebook extension.

Each operation defines a `Call` type for its decoded request and a
`Result` type for its handler's response. The host uses `event`
to publish the extension's record and `handle` to dispatch a call to
the handlers for one notebook.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Final, Protocol, TypeAlias, assert_never

import msgspec
from msgspec import UNSET, Meta, Struct, UnsetType

from marimo._core import protocol, result
from marimo._core.protocol import RuntimeId, Timestamp
from marimo._core.protocol.api import MutationProblem
from marimo._core.stream import ExtensionEvent

BreakpointLine: TypeAlias = Annotated[int, Meta(ge=1)]


class Breakpoints(Struct, frozen=True):
    cells: Annotated[
        dict[str, tuple[BreakpointLine, ...]],
        Meta(description="One-based breakpoint lines by cell id."),
    ]
    runtime_id: RuntimeId


class MarimoBreakpointsMessage(Struct, frozen=True):
    marimo_breakpoints: Breakpoints = msgspec.field(name="marimo.breakpoints")
    request_id: (
        Annotated[
            str,
            Meta(
                description="The `Idempotency-Key` of the request that caused this event. Omitted when no request did, and on snapshots unless that request's work is still in progress."
            ),
        ]
        | UnsetType
    ) = UNSET
    time: (
        Annotated[
            Timestamp,
            Meta(
                description="When the host published this event. Present on live and replayed events; omitted on snapshots."
            ),
        ]
        | UnsetType
    ) = UNSET


class ReplaceBreakpointsRequest(
    Struct, frozen=True, forbid_unknown_fields=True
):
    cells: Annotated[
        dict[str, tuple[BreakpointLine, ...]],
        Meta(description="One-based breakpoint lines by cell id."),
    ]


class MarimoBreakpointsEvent(
    ExtensionEvent, frozen=True, tag="marimo.breakpoints"
):
    data: MarimoBreakpointsMessage


def event(
    record: Breakpoints,
    *,
    request_id: str | UnsetType = UNSET,
    time: datetime | UnsetType = UNSET,
) -> MarimoBreakpointsEvent:
    return MarimoBreakpointsEvent(
        MarimoBreakpointsMessage(
            marimo_breakpoints=record, request_id=request_id, time=time
        )
    )


class Replace:
    """Replace the current runtime's debugger breakpoints."""

    ID: Final = "notebook.extensions.breakpoints.replace"
    METHOD: Final = "PUT"
    PATH: Final = "/extensions/marimo.breakpoints/notebooks/{notebook_id}"

    class Params(msgspec.Struct, frozen=True):
        notebook_id: protocol.NotebookId

    class Headers(msgspec.Struct, frozen=True):
        idempotency_key: str = msgspec.field(name="idempotency-key")

    class Call(
        msgspec.Struct,
        frozen=True,
        tag_field="operation",
        tag="notebook.extensions.breakpoints.replace",
    ):
        params: Replace.Params
        headers: Replace.Headers
        body: ReplaceBreakpointsRequest

    Result: TypeAlias = result.Result[
        Breakpoints, MutationProblem | protocol.NoRuntimeProblem
    ]


class Handlers(Protocol):
    """Operations an implementation of `marimo.breakpoints` must provide."""

    async def replace(self, call: Replace.Call, /) -> Replace.Result: ...


OPERATIONS = (Replace,)
Call: TypeAlias = Replace.Call


async def handle(
    handlers: Handlers, call: Call
) -> result.Result[
    tuple[int, msgspec.Struct | None],
    MutationProblem | protocol.NoRuntimeProblem,
]:
    match call:
        case Replace.Call():
            return protocol.api.answered(200, await handlers.replace(call))
    assert_never(call)
