# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeAlias

from marimo._config.deprecations import DEPRECATED_ENV_VARS

if TYPE_CHECKING:
    from marimo._config.config import PartialMarimoConfig

ConfigPath = tuple[str, ...]

ConfigSource: TypeAlias = (
    Path
    | Literal[
        "env_var",
        "deprecated_env_var",
        "cli",
        "default",
        "inferred",
        "override",
        "MARIMO_RESTRICT_SHARING",
    ]
)


def env_var_name(path: ConfigPath) -> str:
    """Name the environment variable supplying a setting or collection entry."""
    from marimo._config.config_schema import MarimoConfig
    from marimo._config.schema_utils import config_leaf_types

    leaves = config_leaf_types(MarimoConfig)
    for length in range(1, len(path) + 1):
        if path[:length] in leaves:
            return "MARIMO_" + "_".join(path[:length]).upper()
    return "MARIMO_" + "_".join(path).upper()


def format_config_source(path: ConfigPath, source: ConfigSource) -> str:
    if source == "deprecated_env_var":
        return f"env var: {DEPRECATED_ENV_VARS[path]} (deprecated)"
    if source == "env_var":
        return f"env var: {env_var_name(path)}"
    if source == "MARIMO_RESTRICT_SHARING":
        return f"env var: {source}"
    return str(source)


@dataclass
class ConfigLayer:
    """Sparse settings from a single source."""

    config: PartialMarimoConfig
    source: ConfigSource


@dataclass
class ResolvedConfig:
    """Effective settings with provenance kept separate from their values."""

    config: PartialMarimoConfig
    origins: dict[ConfigPath, ConfigSource]

    @property
    def override_paths(self) -> tuple[ConfigPath, ...]:
        """Settings explicitly overridden above file and environment sources."""
        return tuple(
            path
            for path, source in self.origins.items()
            if source in ("override", "cli")
        )
