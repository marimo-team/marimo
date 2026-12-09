# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import copy
from functools import cache
from typing import TYPE_CHECKING, Any

from msgspec.inspect import (
    DictType,
    Metadata,
    StructType,
    Type as MsgspecType,
    UnionType,
    type_info,
)

from marimo import _loggers

if TYPE_CHECKING:
    from collections.abc import Iterator

    from marimo._ast.app_config import _AppConfig
    from marimo._config.config_schema import MarimoConfig
    from marimo._config.provenance import ConfigLayer, ConfigPath

LOGGER = _loggers.marimo_logger()


# TODO: Remove these compatibility aliases in marimo v1.
CONFIG_ALIASES = {
    "display": {"default_width": "notebook_width"},
    "runtime": {
        "default_sql_output": "sql_output",
        "default_auto_download": "auto_download",
    },
}

DEPRECATED_ENV_VARS: dict[ConfigPath, str] = {
    (
        "runtime",
        "auto_instantiate",
    ): "_MARIMO_CONFIG_OVERLOAD_RUNTIME_AUTO_INSTANTIATE",
    ("runtime", "output_max_bytes"): "MARIMO_OUTPUT_MAX_BYTES",
    ("runtime", "std_stream_max_bytes"): "MARIMO_STD_STREAM_MAX_BYTES",
    ("runtime", "sql_default_limit"): "MARIMO_SQL_DEFAULT_LIMIT",
    ("server", "skip_update_check"): "MARIMO_SKIP_UPDATE_CHECK",
    ("server", "session_cookie_secure"): "MARIMO_SESSION_COOKIE_SECURE",
    ("server", "session_secret"): "MARIMO_SESSION_SECRET",
}


APP_CONFIG_SETTINGS = {
    "width": ("display", "notebook_width"),
    "sql_output": ("runtime", "sql_output"),
    "auto_download": ("runtime", "auto_download"),
    "css_file": ("display", "custom_css"),
    "html_head_file": ("display", "html_head_file"),
}


def app_config_patch(options: dict[str, Any]) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    for name, (section, key) in APP_CONFIG_SETTINGS.items():
        if name in options:
            value = options[name]
            if name == "css_file":
                value = [value] if value else []
            elif name == "html_head_file":
                value = value or ""
            patch.setdefault(section, {})[key] = value
    return patch


def notebook_document_options(options: dict[str, Any]) -> dict[str, Any]:
    """Retain document options after consuming legacy notebook settings."""
    return {
        key: value
        for key, value in options.items()
        if key not in APP_CONFIG_SETTINGS
    }


def legacy_app_settings(paths: tuple[ConfigPath, ...]) -> set[str]:
    return {
        name for name, path in APP_CONFIG_SETTINGS.items() if path in paths
    }


def reset_legacy_app_settings(
    config: _AppConfig, paths: tuple[ConfigPath, ...]
) -> None:
    from marimo._ast.app_config import _AppConfig

    defaults = _AppConfig()
    for name in legacy_app_settings(paths):
        setattr(config, name, getattr(defaults, name))
        config._explicit_fields.discard(name)


def resolve_legacy_notebook_config(
    user_config: MarimoConfig | dict[str, Any],
    overrides: dict[str, Any],
    app_config: _AppConfig | None = None,
) -> MarimoConfig:
    """Adapt legacy rendering inputs to ordinary configuration layers."""
    from marimo._config.config_schema import MarimoConfig
    from marimo._config.manager import (
        MarimoConfigManager,
        OverrideConfigReader,
    )
    from marimo._config.store import MemoryConfigStore

    user = (
        user_config.to_dict()
        if isinstance(user_config, MarimoConfig)
        else user_config
    )
    return MarimoConfigManager(
        MemoryConfigStore(user, source_id="user", label="User configuration"),
        OverrideConfigReader(
            app_config_patch(app_config.explicit_dict()) if app_config else {}
        ),
        OverrideConfigReader(overrides),
    ).get_config(hide_secrets=False)


def normalize_deprecated_config(config: dict[str, Any]) -> dict[str, Any]:
    """Normalize legacy names and values within one configuration layer."""
    normalized = copy.deepcopy(config)
    for section, aliases in CONFIG_ALIASES.items():
        values = normalized.get(section)
        if isinstance(values, dict):
            for old, new in aliases.items():
                if old in values:
                    values.setdefault(new, values.pop(old))
    completion = normalized.get("completion")
    if isinstance(completion, dict) and completion.get("copilot") == "codeium":
        completion["copilot"] = False
    runtime = normalized.get("runtime")
    if isinstance(runtime, dict):
        auto_reload = runtime.get("auto_reload")
        if auto_reload is False:
            runtime["auto_reload"] = "off"
        elif auto_reload is True or auto_reload == "detect":
            runtime["auto_reload"] = "lazy"
    return normalized


@cache
def _config_type_info() -> MsgspecType:
    from marimo._config.config_schema import MarimoConfig

    return type_info(MarimoConfig)


def _deprecated_fields(
    annotation: MsgspecType, value: object, path: ConfigPath = ()
) -> Iterator[tuple[ConfigPath, str]]:
    if isinstance(annotation, Metadata):
        if (annotation.extra or {}).get("deprecated"):
            guidance = (annotation.extra_json_schema or {}).get(
                "description", ""
            )
            yield path, guidance
            return
        annotation = annotation.type
    if isinstance(annotation, UnionType):
        for variant in annotation.types:
            yield from _deprecated_fields(variant, value, path)
    elif isinstance(annotation, StructType):
        if isinstance(value, dict):
            for item in annotation.fields:
                if item.encode_name in value:
                    yield from _deprecated_fields(
                        item.type,
                        value[item.encode_name],
                        (*path, item.encode_name),
                    )
    elif isinstance(annotation, DictType) and isinstance(value, dict):
        for entry in value.values():
            # Record keys are user values, so keep them out of diagnostics.
            yield from _deprecated_fields(
                annotation.value_type, entry, (*path, "*")
            )


@cache
def _warn_deprecated_field(
    path: ConfigPath, source: str, guidance: str
) -> None:
    LOGGER.warning(
        "Configuration field %s from %s is deprecated.%s",
        ".".join(path),
        source,
        f" {guidance}" if guidance else "",
        extra={"omit_log_prefix": True},
    )


def warn_deprecated_fields(layer: ConfigLayer) -> None:
    """Warn once per explicitly supplied deprecated field and source."""
    from marimo._config.config_schema import MarimoConfig
    from marimo._config.provenance import format_config_source
    from marimo._config.resolver import config_paths
    from marimo._config.schema_utils import config_leaf_types

    if layer.source in ("default", "inferred"):
        return
    for section, aliases in CONFIG_ALIASES.items():
        values = layer.config.get(section)
        if isinstance(values, dict):
            for alias, canonical in aliases.items():
                if alias in values:
                    alias_path = (section, alias)
                    _warn_deprecated_field(
                        alias_path,
                        format_config_source(alias_path, layer.source),
                        f"Use `{section}.{canonical}` instead.",
                    )
    for path, guidance in _deprecated_fields(
        _config_type_info(), layer.config
    ):
        source_paths = (
            config_paths(
                layer.config,
                leaf_paths=frozenset(config_leaf_types(MarimoConfig)),
            )
            if layer.source == "env_var"
            else (path,)
        )
        for supplied in source_paths:
            if all(
                field == "*" or field == key
                for field, key in zip(path, supplied, strict=False)
            ):
                _warn_deprecated_field(
                    path,
                    format_config_source(supplied, layer.source),
                    guidance,
                )
