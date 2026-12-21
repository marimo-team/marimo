# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import copy
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import msgspec

from marimo import _loggers
from marimo._config.config import merge_config_dict
from marimo._config.config_schema import MarimoConfig
from marimo._config.deprecations import (
    legacy_app_settings,
)
from marimo._config.manager import ProjectConfigReader, ScriptConfigReader
from marimo._config.notebook import update_config_header
from marimo._config.provenance import ConfigLayer, ConfigPath, ConfigSource
from marimo._config.reader import sanitize_script_metadata_config
from marimo._config.resolver import config_paths
from marimo._config.schema_utils import config_leaf_types
from marimo._config.store import ConfigStore
from marimo._schemas.serialization import (
    AppInstantiation,
    Header,
    NotebookSerializationV1,
)
from marimo._session.notebook.writer import NotebookWriter

if TYPE_CHECKING:
    from collections.abc import Callable


LOGGER = _loggers.marimo_logger()


def _get(config: dict[str, Any], path: ConfigPath) -> Any:
    current: Any = config
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return msgspec.UNSET
        current = current[key]
    return current


def _set(config: dict[str, Any], path: ConfigPath, value: Any) -> None:
    current = config
    for key in path[:-1]:
        current = current.setdefault(key, {})
    current[path[-1]] = value


@dataclass(frozen=True)
class NotebookMetadata:
    header: str
    options: dict[str, Any]


class NotebookMetadataEditor(Protocol):
    """Read and atomically edit metadata without exposing notebook cells."""

    @property
    def path(self) -> str | None: ...

    def read_metadata(self) -> NotebookMetadata: ...

    def edit_metadata(
        self, transform: Callable[[NotebookMetadata], NotebookMetadata]
    ) -> str: ...


class _FileMetadataEditor:
    def __init__(self, path: str | None) -> None:
        self.path = path
        self.metadata = NotebookMetadata("", {})
        self.writer = NotebookWriter()

    def read_metadata(self) -> NotebookMetadata:
        if self.path is not None and Path(self.path).is_file():
            from marimo._session.notebook.serializer import (
                get_notebook_serializer,
            )

            path = Path(self.path)
            contents = path.read_text(encoding="utf-8")
            notebook = get_notebook_serializer(
                path, contents=contents, default=".py"
            ).deserialize(contents, self.path)
            return NotebookMetadata(
                notebook.header.value if notebook.header else "",
                dict(notebook.app.options),
            )
        return copy.deepcopy(self.metadata)

    def edit_metadata(
        self, transform: Callable[[NotebookMetadata], NotebookMetadata]
    ) -> str:
        with self.writer.lock:
            if self.path is None:
                self.metadata = transform(self.read_metadata())
                return ""

            def apply(
                header: str, options: dict[str, Any]
            ) -> tuple[str, dict[str, Any]]:
                metadata = transform(NotebookMetadata(header, options))
                return metadata.header, metadata.options

            return self.writer.write_ir(
                Path(self.path),
                notebook=None
                if Path(self.path).exists()
                else NotebookSerializationV1(
                    header=Header(value=self.metadata.header),
                    app=AppInstantiation(options=self.metadata.options),
                ),
                persist=True,
                config_transform=apply,
            )


class NotebookConfigStore(ScriptConfigReader, ConfigStore):
    """Persist sparse notebook settings through its shared source writer."""

    supports_null = False
    live_updates = False

    def __init__(
        self,
        filename: str | None,
        *,
        editor: NotebookMetadataEditor | None = None,
    ) -> None:
        self._editor = editor
        self._file_editor = _FileMetadataEditor(filename)
        ScriptConfigReader.__init__(self, filename)
        ConfigStore.__init__(
            self, source_id="notebook", label="Notebook configuration"
        )
        self.last_content = ""

    @property
    def filename(self) -> str | None:
        return (
            self._editor.path if self._editor is not None else self._filename
        )

    @filename.setter
    def filename(self, filename: str | None) -> None:
        self._filename = filename
        self._file_editor.path = filename
        self._read_config.cache_clear()

    @property
    def source(self) -> ConfigSource:
        return (
            Path(self.filename) if self.filename is not None else Path(self.id)
        )

    def bind(self, editor: NotebookMetadataEditor | None) -> None:
        if self._editor is not None:
            self._filename = self._editor.path
            self._file_editor.path = self._filename
            self._file_editor.metadata = self._editor.read_metadata()
        self._editor = editor
        self._read_config.cache_clear()

    def read(self) -> dict[str, Any]:
        if self._editor is None and self.filename is not None:
            return super().read()
        try:
            metadata = (self._editor or self._file_editor).read_metadata()
            return self._parse_config(metadata.header, metadata.options)
        except (OSError, ValueError, TypeError) as error:
            LOGGER.error(
                "Could not load notebook configuration from %s: %s",
                self.source,
                error,
            )
            return {}

    def read_layer(self) -> ConfigLayer:
        layer = super().read_layer()
        if self._editor is not None and self.filename is not None:
            layer.config = ProjectConfigReader(self.filename)._resolve_dotenv(
                layer.config
            )
        return layer

    def edit(
        self,
        edit: Callable[[dict[str, Any]], None],
        *,
        request_id: str | None = None,
        paths: tuple[ConfigPath, ...] = (),
    ) -> None:
        applied: tuple[ConfigPath, ...] = ()
        removed_options: set[str] = set()
        markdown = bool(
            self.filename and self.filename.endswith((".md", ".qmd"))
        )

        def transform(
            header: str, options: dict[str, Any]
        ) -> tuple[str, dict[str, Any]]:
            nonlocal applied, removed_options
            before = self._parse_config(header, options)
            candidate = copy.deepcopy(before)
            edit(candidate)
            candidate = merge_config_dict({}, candidate)
            leaves = frozenset(config_leaf_types(MarimoConfig))
            applied = paths or tuple(
                path
                for path in dict.fromkeys(
                    (
                        *config_paths(before, leaf_paths=leaves),
                        *config_paths(candidate, leaf_paths=leaves),
                    )
                )
                if _get(before, path) != _get(candidate, path)
            )
            patch: dict[str, Any] = {}
            unset = []
            for path in applied:
                value = _get(candidate, path)
                if value is msgspec.UNSET:
                    unset.append(path)
                else:
                    _set(patch, path, value)
            MarimoConfig.from_dict(patch)
            allowed = sanitize_script_metadata_config(
                {"tool": {"marimo": patch}}
            )
            if any(
                _get(allowed, path) is msgspec.UNSET
                for path in applied
                if _get(candidate, path) is not msgspec.UNSET
            ):
                raise ValueError(
                    "This setting cannot be written to notebook metadata"
                )
            removed_options = legacy_app_settings(applied)
            updated = update_config_header(
                header, patch, markdown=markdown, unset=tuple(unset)
            )
            return updated, {
                key: value
                for key, value in options.items()
                if key not in removed_options
            }

        def edit_metadata(metadata: NotebookMetadata) -> NotebookMetadata:
            header, options = transform(metadata.header, metadata.options)
            return NotebookMetadata(header, options)

        self.last_content = (self._editor or self._file_editor).edit_metadata(
            edit_metadata
        )
        self._read_config.cache_clear()
        if applied:
            self.changed(request_id, applied)
