# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import copy
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import msgspec

from marimo import _loggers
from marimo._config.config import merge_config_dict
from marimo._config.config_schema import MarimoConfig
from marimo._config.deprecations import (
    legacy_app_settings,
    reset_legacy_app_settings,
)
from marimo._config.manager import PyprojectConfigReader, ScriptConfigReader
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

    from marimo._session.notebook.file_manager import AppFileManager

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


class NotebookConfigStore(ScriptConfigReader, ConfigStore):
    """Persist sparse notebook settings through its shared source writer."""

    supports_null = False
    live_updates = False

    def __init__(
        self,
        filename: str | None,
        *,
        file_manager: AppFileManager | None = None,
    ) -> None:
        self._file_manager = file_manager
        ScriptConfigReader.__init__(self, filename)
        ConfigStore.__init__(
            self, source_id="notebook", label="Notebook configuration"
        )
        self._writer = NotebookWriter()
        self._memory = NotebookSerializationV1(
            app=AppInstantiation(options={})
        )
        self.last_content = ""

    @property
    def filename(self) -> str | None:
        return (
            self._file_manager.path
            if self._file_manager is not None
            else self._filename
        )

    @filename.setter
    def filename(self, filename: str | None) -> None:
        self._filename = filename
        self._read_config.cache_clear()

    @property
    def source(self) -> ConfigSource:
        return (
            Path(self.filename) if self.filename is not None else Path(self.id)
        )

    def bind(self, file_manager: AppFileManager | None) -> None:
        if self._file_manager is not None:
            self._filename = self._file_manager.path
            self._memory = self._file_manager.app.to_ir()
            if self._file_manager._pending_config:
                self._memory = replace(
                    self._memory,
                    header=Header(
                        value=update_config_header(
                            self._memory.header.value
                            if self._memory.header
                            else "",
                            self._file_manager._pending_config,
                        )
                    ),
                )
        self._file_manager = file_manager
        self._read_config.cache_clear()
        if file_manager is not None:
            file_manager.config_store = self

    def _notebook(self) -> NotebookSerializationV1:
        if self._file_manager is not None:
            return self._file_manager.app.to_ir()
        return self._memory

    def read(self) -> dict[str, Any]:
        if self._file_manager is None and self.filename is not None:
            return super().read()
        try:
            if self._file_manager is not None:
                header = self._file_manager.app._app._header or ""
                options = self._file_manager.app.config.explicit_dict()
                values = self._parse_config(header, options)
                return merge_config_dict(
                    values, self._file_manager._pending_config
                )
            notebook = self._notebook()
            return self._parse_config(
                notebook.header.value if notebook.header else "",
                notebook.app.options,
            )
        except (OSError, ValueError, TypeError) as error:
            LOGGER.error(
                "Could not load notebook configuration from %s: %s",
                self.source,
                error,
            )
            return {}

    def read_layer(self) -> ConfigLayer:
        layer = super().read_layer()
        if self._file_manager is not None and self.filename is not None:
            layer.config = PyprojectConfigReader(
                self.filename
            )._resolve_dotenv(layer.config)
        return layer

    def edit(
        self,
        edit: Callable[[dict[str, Any]], None],
        *,
        request_id: str | None = None,
        paths: tuple[ConfigPath, ...] = (),
    ) -> None:
        manager = self._file_manager
        writer = manager.writer if manager is not None else self._writer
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

        with writer.lock:
            before_content = writer.last_content
            if (
                manager is not None
                and manager.filename is not None
                and before_content is None
            ):
                before_content = manager.storage.read(
                    Path(manager.filename)
                ).strip()
            notebook = (
                self._notebook()
                if manager is not None or self.filename is None
                else None
            )
            saved_cells = (
                list(manager.app.cell_manager.document.cells)
                if manager is not None
                else []
            )
            if self.filename is None:
                assert notebook is not None
                header = notebook.header.value if notebook.header else ""
                if manager is not None and manager._pending_config:
                    header = update_config_header(
                        header, manager._pending_config
                    )
                header, options = transform(header, dict(notebook.app.options))
                self._memory = replace(
                    notebook,
                    header=Header(value=header),
                    app=AppInstantiation(options=options),
                )
                if manager is not None:
                    manager.app._app._header = header
                    manager._pending_config.clear()
                self.last_content = ""
            elif manager is not None:
                assert notebook is not None
                manager._invalidate_autosaves()
                self.last_content = manager._save_file(
                    Path(self.filename),
                    notebook=notebook,
                    persist=True,
                    config_transform=transform,
                )
            else:
                self.last_content = writer.write_ir(
                    Path(self.filename),
                    notebook=notebook
                    if self.filename is None or Path(self.filename).exists()
                    else self._memory,
                    persist=True,
                    config_transform=transform,
                )
            self._read_config.cache_clear()
            if manager is not None:
                reset_legacy_app_settings(manager.app.config, applied)
                manager._refresh_config()
                if manager.on_config_changed is not None and (
                    before_content is None
                    or self.last_content.strip() != before_content
                ):
                    manager.on_config_changed()
                if manager.filename is not None:
                    manager._persisted(saved_cells)
            if applied:
                self.changed(request_id, applied)
