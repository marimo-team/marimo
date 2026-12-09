# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import copy
from abc import abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING

from marimo import _loggers
from marimo._config.config import (
    PartialMarimoConfig,
    merge_config_dict,
    merge_default_config,
    parse_config,
)
from marimo._config.config_schema import MarimoConfig
from marimo._config.deprecations import normalize_deprecated_config
from marimo._config.reader import ConfigReader
from marimo._config.resolver import config_paths
from marimo._config.schema_utils import config_leaf_types
from marimo._config.secrets import remove_secret_placeholders
from marimo._config.utils import drop_none_values

if TYPE_CHECKING:
    from collections.abc import Callable

    from marimo._config.provenance import ConfigPath, ConfigSource

LOGGER = _loggers.marimo_logger()


class ConfigStore(ConfigReader):
    supports_null = True
    live_updates = True

    def __init__(self, *, source_id: str, label: str) -> None:
        self.id = source_id
        self.label = label
        self._listeners: list[
            Callable[[str | None, tuple[ConfigPath, ...]], None]
        ] = []

    @property
    @abstractmethod
    def source(self) -> ConfigSource: ...

    def subscribe(
        self, listener: Callable[[str | None, tuple[ConfigPath, ...]], None]
    ) -> Callable[[], None]:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def changed(
        self, request_id: str | None = None, paths: tuple[ConfigPath, ...] = ()
    ) -> None:
        for listener in tuple(self._listeners):
            try:
                listener(request_id, paths)
            except Exception:
                LOGGER.exception("Could not refresh configuration")

    @abstractmethod
    def edit(
        self,
        edit: Callable[[PartialMarimoConfig], None],
        *,
        request_id: str | None = None,
        paths: tuple[ConfigPath, ...] = (),
    ) -> None: ...

    def save_config(
        self, config: MarimoConfig | PartialMarimoConfig
    ) -> MarimoConfig:
        patch = normalize_deprecated_config(
            remove_secret_placeholders(
                config.to_dict()
                if isinstance(config, MarimoConfig)
                else config
            ),
        )
        current = self.read()
        values = merge_config_dict(current, patch)
        drop_none_values(values)
        candidate = merge_config_dict(parse_config(current).to_dict(), patch)
        drop_none_values(candidate)
        validated = merge_default_config(candidate)

        def replace(current: PartialMarimoConfig) -> None:
            current.clear()
            current.update(values)

        self.edit(
            replace,
            paths=tuple(
                config_paths(
                    patch,
                    leaf_paths=frozenset(config_leaf_types(MarimoConfig)),
                )
            ),
        )
        return validated


class MemoryConfigStore(ConfigStore):
    """Let WASM use the shared configuration API without a user config file."""

    def __init__(
        self, values: PartialMarimoConfig, *, source_id: str, label: str
    ) -> None:
        super().__init__(source_id=source_id, label=label)
        self.values = copy.deepcopy(values)

    def read(self) -> PartialMarimoConfig:
        return copy.deepcopy(self.values)

    @property
    def source(self) -> Path:
        return Path(self.id)

    def edit(
        self,
        edit: Callable[[PartialMarimoConfig], None],
        *,
        request_id: str | None = None,
        paths: tuple[ConfigPath, ...] = (),
    ) -> None:
        candidate = self.read()
        edit(candidate)
        self.values = candidate
        self.changed(request_id, paths)
