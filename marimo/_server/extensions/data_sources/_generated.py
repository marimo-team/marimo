# Copyright 2026 Marimo. All rights reserved.
# AUTO-GENERATED FILE — DO NOT EDIT.
# Regenerate with `make host-protocol-codegen`.
# ruff: noqa: TC003 - msgspec resolves annotations at runtime
"""Python bindings for the `marimo.data_sources` notebook extension.

The host publishes this read-only record with `event`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Final, Literal

import msgspec
from msgspec import UNSET, Meta, Struct, UnsetType

from marimo._core.protocol import RuntimeId, Timestamp
from marimo._core.stream import ExtensionEvent
from marimo._session.model import SessionMode

MODES: Final = frozenset({SessionMode.EDIT})


class DetectedDataSource(Struct, frozen=True):
    category: Literal["database", "catalog", "object-storage"]
    code: str
    confidence: Literal["high", "medium"]
    configuration: tuple[DiscoveryConfiguration, ...]
    displayName: str
    hidesWhen: DiscoveryDialect | DiscoveryStorage
    id: str
    integration: str
    origins: tuple[DiscoveryOrigin, ...]


class DiscoveredDataSources(Struct, frozen=True):
    runtime_id: RuntimeId
    sources: tuple[DetectedDataSource, ...]


class DiscoveryConfiguration(Struct, frozen=True):
    field: str
    value: DiscoveryEnvironmentVariable | DiscoverySafeLiteral


class DiscoveryDialect(Struct, frozen=True, tag_field="kind", tag="dialect"):
    substrings: tuple[str, ...]


class DiscoveryEnvironmentVariable(
    Struct, frozen=True, tag_field="kind", tag="environment-variable"
):
    name: str


class DiscoveryOrigin(Struct, frozen=True):
    label: str
    type: Literal["environment", "configuration"]


class DiscoverySafeLiteral(
    Struct, frozen=True, tag_field="kind", tag="safe-literal"
):
    value: str


class DiscoveryStorage(Struct, frozen=True, tag_field="kind", tag="storage"):
    backendTypes: tuple[str, ...]
    protocols: tuple[str, ...]


class MarimoDataSourcesMessage(Struct, frozen=True):
    marimo_data_sources: DiscoveredDataSources = msgspec.field(
        name="marimo.data_sources"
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


class MarimoDataSourcesEvent(
    ExtensionEvent, frozen=True, tag="marimo.data_sources"
):
    data: MarimoDataSourcesMessage


def event(
    record: DiscoveredDataSources,
    *,
    request_id: str | UnsetType = UNSET,
    time: datetime | UnsetType = UNSET,
) -> MarimoDataSourcesEvent:
    return MarimoDataSourcesEvent(
        MarimoDataSourcesMessage(
            marimo_data_sources=record, request_id=request_id, time=time
        )
    )
