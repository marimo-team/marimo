# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING

from marimo._runtime.virtual_file.storage import FileRegistration

if TYPE_CHECKING:
    from marimo._session.events import SessionEventBus
    from marimo._session.types import Session


class SessionVirtualFiles:
    """Own a session's entries in the manager's live-file index."""

    def __init__(self, index: VirtualFileIndex) -> None:
        self._index = index
        self._names: set[str] = set()
        self._attached = False

    def on_attach(self, session: Session, event_bus: SessionEventBus) -> None:
        del session, event_bus
        self._attached = True

    def on_detach(self) -> None:
        self._attached = False
        for name in self._names:
            del self._index[name]
        self._names.clear()

    def apply(self, record: FileRegistration) -> None:
        if not self._attached:
            return
        name = record.filename
        if record.size is None:
            if name in self._names:
                del self._index[name]
                self._names.remove(name)
        elif name not in self._index or name in self._names:
            self._index[name] = (self, record)
            self._names.add(name)

    def read(self, filename: str, size: int) -> bytes:
        owner, record = self._index[filename]
        if owner is not self or record.size != size:
            raise KeyError(filename)
        return record.storage().read(filename, size)


VirtualFileIndex = dict[str, tuple[SessionVirtualFiles, FileRegistration]]
