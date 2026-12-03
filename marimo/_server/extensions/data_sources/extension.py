# Copyright 2026 Marimo. All rights reserved.
"""Discover database and storage connections once per attached runtime."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

import msgspec

from marimo._messaging.notification import (
    DataSourceDiscoveryResultNotification,
)
from marimo._runtime.commands import DiscoverDataSourcesCommand
from marimo._server.extensions.data_sources import _generated as api
from marimo._utils.asyncio_utils import supervised_task

if TYPE_CHECKING:
    from collections.abc import Iterator

    from marimo._core import protocol
    from marimo._data.data_source_discovery.models import DetectedDataSource
    from marimo._server.extensions.scope import NotebookScope


def record(
    runtime_id: protocol.RuntimeId, sources: list[DetectedDataSource]
) -> api.DiscoveredDataSources:
    """Project the kernel's suggested connections onto the notebook stream."""
    return api.DiscoveredDataSources(
        runtime_id=runtime_id,
        sources=msgspec.convert(
            msgspec.to_builtins(sources),
            type=tuple[api.DetectedDataSource, ...],
        ),
    )


@contextmanager
def open(scope: NotebookScope[api.DiscoveredDataSources]) -> Iterator[None]:  # noqa: A001
    """Retain the first scan for editors that connect after the kernel is ready."""

    async def discover(runtime_id: protocol.RuntimeId) -> None:
        reply = await scope.runtime.request(
            DiscoverDataSourcesCommand, DataSourceDiscoveryResultNotification
        )
        scope.put(record(runtime_id, reply.sources))

    @contextmanager
    def bind(runtime_id: protocol.RuntimeId) -> Iterator[None]:
        task = supervised_task(
            discover(runtime_id), name="discover data sources"
        )
        try:
            yield
        finally:
            task.cancel()
            if scope.record is not None and scope.record.sources:
                scope.put(record(runtime_id, []))

    with scope.runtime.while_ready(bind):
        yield
