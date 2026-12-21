# Copyright 2026 Marimo. All rights reserved.
"""Experimental exporters that read an existing notebook from a host."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from pathlib import PurePosixPath

    from marimo._client import NotebookClient


class ExportError(Exception):
    """The notebook could not be exported."""


class ExportWriter(Protocol):
    def write_bytes(self, name: PurePosixPath, data: bytes, /) -> None: ...


class Exporter(Protocol):
    async def __call__(
        self, client: NotebookClient, writer: ExportWriter, /
    ) -> None: ...
