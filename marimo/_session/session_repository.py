# Copyright 2026 Marimo. All rights reserved.
"""Repository for session storage and retrieval."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from marimo._session.model import ConnectionState
from marimo._session.session import Session
from marimo._types.ids import ConsumerId, SessionId

if TYPE_CHECKING:
    from collections.abc import Mapping

    from marimo._runtime.virtual_file.storage import FileRegistration
    from marimo._server.workspace import MarimoFileKey
    from marimo._session.virtual_files import SessionVirtualFiles


class SessionRepository:
    """In-memory storage for sessions with thread-safe operations."""

    def __init__(self) -> None:
        self._sessions: dict[SessionId, Session] = {}
        self._session_ids: dict[Session, list[SessionId]] = {}
        self._virtual_files: dict[str, SessionVirtualFiles] = {}
        self._lock = asyncio.Lock()

    def get_virtual_file(self, filename: str) -> FileRegistration | None:
        owner = self._virtual_files.get(filename)
        return owner.records.get(filename) if owner is not None else None

    async def add(self, session_id: SessionId, session: Session) -> None:
        """Add a session to the repository."""
        async with self._lock:
            self.add_sync(session_id, session)

    def add_sync(self, session_id: SessionId, session: Session) -> None:
        """Add a session synchronously (use when not in async context)."""
        if self._sessions.get(session_id) is session:
            return
        self.remove_sync(session_id)
        if session not in self._session_ids:
            session.virtual_files.attach(self._virtual_files)
            self._session_ids[session] = []
        self._sessions[session_id] = session
        self._session_ids[session].append(session_id)

    async def get(self, session_id: SessionId) -> Session | None:
        """Get a session by its ID."""
        async with self._lock:
            return self._sessions.get(session_id)

    def get_sync(self, session_id: SessionId) -> Session | None:
        """Get a session synchronously."""
        return self._sessions.get(session_id)

    def get_by_consumer_id(self, consumer_id: ConsumerId) -> Session | None:
        """Find a session by consumer ID (for kiosk mode)."""
        for session in self._sessions.values():
            if session.room.get_consumer(consumer_id) is not None:
                return session
        return None

    def get_by_file_key(
        self, file_key: MarimoFileKey, resolved_path: str | None = None
    ) -> Session | None:
        """Get a session by file key."""
        sessions = self.get_all_by_file_key(file_key, resolved_path)
        return sessions[0] if sessions else None

    def get_all_by_file_key(
        self, file_key: MarimoFileKey, resolved_path: str | None = None
    ) -> list[Session]:
        """Get all sessions for a notebook file key.

        When `resolved_path` is provided, a session matches on its current
        filesystem path. Otherwise, it matches on the key it was created
        under (`initialization_id`). File keys can be workspace-relative, so
        callers must resolve them through the workspace (not against the
        server CWD) before comparing to session paths.
        """
        return [
            session
            for session in self._sessions.values()
            if (
                session.app_file_manager.path == resolved_path
                if resolved_path is not None
                else session.initialization_id == file_key
            )
        ]

    def get_by_file_path(self, file_path: str) -> list[Session]:
        """Get all sessions associated with a file path."""
        import os

        abs_path = os.path.abspath(file_path)
        return [
            session
            for session in self._sessions.values()
            if session.app_file_manager.path == abs_path
        ]

    @property
    def sessions(self) -> Mapping[SessionId, Session]:
        """Get all sessions as a dict."""
        return dict(self._sessions)

    def get_all(self) -> list[Session]:
        """Get all sessions."""
        return list(self._sessions.values())

    def get_all_session_ids(self) -> list[SessionId]:
        """Get all session IDs."""
        return list(self._sessions.keys())

    def get_active_sessions(self) -> list[Session]:
        """Get all sessions with open connections."""
        return [
            session
            for session in self._sessions.values()
            if session.connection_state() == ConnectionState.OPEN
        ]

    async def remove(self, session_id: SessionId) -> Session | None:
        """Remove and return a session."""
        async with self._lock:
            return self.remove_sync(session_id)

    def remove_sync(self, session_id: SessionId) -> Session | None:
        """Remove a session synchronously."""
        session = self._sessions.pop(session_id, None)
        if session is not None:
            ids = self._session_ids[session]
            ids.remove(session_id)
            if not ids:
                session.virtual_files.detach()
                del self._session_ids[session]
        return session

    def get_session_id(self, session: Session) -> SessionId | None:
        """Get the session ID for a session object."""
        ids = self._session_ids.get(session)
        return ids[-1] if ids else None

    async def update_session_id(
        self, old_id: SessionId, new_id: SessionId
    ) -> bool:
        """Update a session's ID (for resume operations)."""
        async with self._lock:
            return self.update_session_id_sync(old_id, new_id)

    def update_session_id_sync(
        self, old_id: SessionId, new_id: SessionId
    ) -> bool:
        """Update a session's ID synchronously."""
        if old_id not in self._sessions:
            return False

        if new_id != old_id:
            self.remove_sync(new_id)
            session = self._sessions.pop(old_id)
            self._sessions[new_id] = session
            ids = self._session_ids[session]
            ids.remove(old_id)
            ids.append(new_id)

        return True

    async def clear(self) -> None:
        """Clear all sessions."""
        async with self._lock:
            self.clear_sync()

    def clear_sync(self) -> None:
        """Clear all sessions synchronously."""
        for session in self._session_ids:
            session.virtual_files.detach()
        self._sessions.clear()
        self._session_ids.clear()

    def __len__(self) -> int:
        """Get the number of sessions."""
        return len(self._sessions)
