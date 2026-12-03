# Copyright 2026 Marimo. All rights reserved.
"""Retain the current kernel's suggested database and storage connections."""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

import msgspec

from marimo._server.extensions.data_sources import _generated as api

if TYPE_CHECKING:
    from collections.abc import Iterator

    from marimo._core import protocol
    from marimo._messaging.notification import (
        DataSourcesDiscoveredNotification,
    )
    from marimo._server.extensions.scope import NotebookScope
    from marimo._session.state.session_view import SessionView


@contextmanager
def bind(
    scope: NotebookScope[api.DiscoveredDataSources],
    runtime_id: protocol.RuntimeId,
    view: SessionView,
) -> Iterator[None]:
    """Publish the scan and withdraw its suggestions when the runtime detaches."""

    def publish(notification: DataSourcesDiscoveredNotification) -> None:
        sources = msgspec.convert(
            msgspec.to_builtins(notification.sources),
            type=tuple[api.DetectedDataSource, ...],
        )
        scope.put(
            api.DiscoveredDataSources(runtime_id=runtime_id, sources=sources)
        )

    try:
        with view.watch_data_sources(publish):
            yield
    finally:
        if scope.record is not None and scope.record.sources:
            scope.put(
                api.DiscoveredDataSources(runtime_id=runtime_id, sources=())
            )


@contextmanager
def open(scope: NotebookScope[api.DiscoveredDataSources]) -> Iterator[None]:  # noqa: A001
    """Follow discovery across the notebook's runtime replacements."""
    with scope.runtime.while_ready(
        lambda runtime_id: bind(scope, runtime_id, scope.runtime.session_view)
    ):
        yield
