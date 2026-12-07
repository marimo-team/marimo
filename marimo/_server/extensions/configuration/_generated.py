# Copyright 2026 Marimo. All rights reserved.
# AUTO-GENERATED FILE — DO NOT EDIT.
# Regenerate with `make host-protocol-codegen`.
# ruff: noqa: TC003 - msgspec resolves annotations at runtime
"""Python bindings for the `marimo.configuration` notebook extension.

Each operation defines a `Call` type for its decoded request and a
`Result` type for its handler's response. The host uses `event`
to publish the extension's record and `handle` to dispatch a call to
the handlers for one notebook.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Final, Literal, Protocol, TypeAlias, assert_never

import msgspec
from msgspec import UNSET, Meta, Struct, UnsetType

from marimo._core import protocol, result
from marimo._core.protocol import JsonValue, Timestamp
from marimo._core.protocol.api import MutationProblem
from marimo._core.stream import ExtensionEvent


class Configuration(Struct, frozen=True):
    effective_config: dict[str, JsonValue]
    provenance: tuple[ConfigurationOrigin, ...]
    source_values: dict[str, dict[str, JsonValue]]
    sources: tuple[ConfigurationSource, ...]


class ConfigurationChange(Struct, frozen=True, forbid_unknown_fields=True):
    path: tuple[str, ...]
    unset: Literal[True] | UnsetType = UNSET
    value: JsonValue | UnsetType = UNSET


class ConfigurationOrigin(Struct, frozen=True):
    path: tuple[str, ...]
    source_id: str


class ConfigurationSource(Struct, frozen=True):
    id: str
    label: str
    writable: bool


class MarimoConfigurationMessage(Struct, frozen=True):
    marimo_configuration: Configuration = msgspec.field(
        name="marimo.configuration"
    )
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


class SetConfigurationRequest(Struct, frozen=True, forbid_unknown_fields=True):
    changes: tuple[ConfigurationChange, ...]
    source_id: str


class MarimoConfigurationEvent(
    ExtensionEvent, frozen=True, tag="marimo.configuration"
):
    data: MarimoConfigurationMessage


def event(
    record: Configuration,
    *,
    request_id: str | UnsetType = UNSET,
    time: datetime | UnsetType = UNSET,
) -> MarimoConfigurationEvent:
    return MarimoConfigurationEvent(
        MarimoConfigurationMessage(
            marimo_configuration=record, request_id=request_id, time=time
        )
    )


class Set:
    """Set configuration values."""

    ID: Final = "notebook.extensions.configuration.set"
    METHOD: Final = "PATCH"
    PATH: Final = "/extensions/marimo.configuration/notebooks/{notebook_id}"

    class Params(msgspec.Struct, frozen=True):
        notebook_id: protocol.NotebookId

    class Headers(msgspec.Struct, frozen=True):
        idempotency_key: str = msgspec.field(name="idempotency-key")

    class Call(
        msgspec.Struct,
        frozen=True,
        tag_field="operation",
        tag="notebook.extensions.configuration.set",
    ):
        params: Set.Params
        headers: Set.Headers
        body: SetConfigurationRequest

    Result: TypeAlias = result.Result[
        Configuration, MutationProblem | protocol.ValidationProblem
    ]


class Handlers(Protocol):
    """Operations an implementation of `marimo.configuration` must provide."""

    async def set(self, call: Set.Call, /) -> Set.Result: ...


OPERATIONS = (Set,)
Call: TypeAlias = Set.Call


async def handle(
    handlers: Handlers, call: Call
) -> result.Result[
    tuple[int, msgspec.Struct | None],
    MutationProblem | protocol.ValidationProblem,
]:
    match call:
        case Set.Call():
            return protocol.api.answered(200, await handlers.set(call))
    assert_never(call)
