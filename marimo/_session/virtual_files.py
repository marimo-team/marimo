# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from marimo._runtime.virtual_file.storage import FileRegistration


class SessionVirtualFiles:
    """Live kernel registrations for exports and the app's file endpoint."""

    def __init__(self) -> None:
        self._closed = False
        self._records: dict[str, FileRegistration] = {}
        self._index: dict[str, SessionVirtualFiles] | None = None

    @property
    def records(self) -> Mapping[str, FileRegistration]:
        return self._records

    def attach(self, index: dict[str, SessionVirtualFiles]) -> None:
        self.detach()
        self._index = index
        for record in list(self._records.values()):
            self.apply(record)

    def detach(self) -> None:
        if self._index is not None:
            for filename in self._records:
                del self._index[filename]
            self._index = None

    def close(self) -> None:
        self._closed = True
        self.detach()
        self._records.clear()

    def apply(self, record: FileRegistration) -> None:
        if self._closed:
            return
        name = record.filename
        if record.size is None:
            if (
                self._records.pop(name, None) is not None
                and self._index is not None
            ):
                del self._index[name]
            return
        if self._index is not None:
            indexed = self._index.get(name)
            if indexed is not None and indexed is not self:
                # A different session already owns this live name.
                self._records.pop(name, None)
                return
            self._index[name] = self
        self._records[name] = record
