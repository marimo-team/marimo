# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import copy
import types
from functools import cache
from typing import Annotated, Any, TypeVar, Union, get_args, get_origin

from msgspec import Meta
from msgspec.structs import fields

from marimo._config.config import PartialMarimoConfig
from marimo._config.config_schema import MarimoConfig
from marimo._config.schema_utils import Config

SECRET_PLACEHOLDER = "********"


def redact_secrets_partial(
    config: PartialMarimoConfig, *, mask_collections: bool = False
) -> PartialMarimoConfig:
    """Redact sensitive values, optionally masking collections for round trips.

    Typed frontend callers omit sensitive collections; the configuration
    extension uses placeholders so replacements can preserve hidden values.
    """
    return _redact_dict(config, mask_collections=mask_collections)


def redact_secrets(config: MarimoConfig) -> MarimoConfig:
    return MarimoConfig.from_dict(_redact_dict(config.to_dict()))


@cache
def _sensitive_paths(annotation: Any) -> tuple[tuple[str, ...], ...]:
    """Find paths marked `sensitive` in schema metadata, including union variants.

    Paths use encoded field names and `*` for every dictionary value or list
    element. An empty path means the annotated value itself is sensitive;
    an empty result means no sensitive fields were found.
    """
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is Annotated:
        if any(
            isinstance(extra, Meta) and (extra.extra or {}).get("sensitive")
            for extra in args[1:]
        ):
            return ((),)
        return _sensitive_paths(args[0])
    if isinstance(annotation, type) and issubclass(annotation, Config):
        return tuple(
            (item.encode_name, *path)
            for item in fields(annotation)
            for path in _sensitive_paths(item.type)
        )
    if origin in (Union, types.UnionType):
        return tuple(
            dict.fromkeys(
                path for arg in args for path in _sensitive_paths(arg)
            )
        )
    if origin in (dict, list):
        return tuple(("*", *path) for path in _sensitive_paths(args[-1]))
    return ()


def _redact_dict(
    config: PartialMarimoConfig, *, mask_collections: bool = False
) -> PartialMarimoConfig:
    """Return a configuration copy with sensitive values redacted."""

    def deep_remove_from_path(path: tuple[str, ...], obj: object) -> None:
        if not path:
            return
        if isinstance(obj, list):
            remaining = path[1:] if path[0] == "*" else path
            for index, item in enumerate(obj):
                if path == ("*",):
                    if item:
                        obj[index] = SECRET_PLACEHOLDER
                else:
                    deep_remove_from_path(remaining, item)
            return
        if not isinstance(obj, dict):
            return

        key, *remaining_path = path
        if key == "*":
            for name, value in obj.items():
                if remaining_path:
                    deep_remove_from_path(tuple(remaining_path), value)
                elif value:
                    obj[name] = SECRET_PLACEHOLDER
        elif key in obj:
            if remaining_path:
                deep_remove_from_path(tuple(remaining_path), obj[key])
            elif obj[key]:
                if isinstance(obj[key], (list, dict)) and not mask_collections:
                    del obj[key]
                else:
                    obj[key] = SECRET_PLACEHOLDER

    new_config = copy.deepcopy(config)
    # Removed credentials can survive as unknown fields in saved configurations.
    if isinstance(completion := new_config.get("completion"), dict):
        completion.pop("codeium_api_key", None)

    # Unknown provider tables are retained for compatibility across versions.
    for path in (("ai", "*", "api_key"), *_sensitive_paths(MarimoConfig)):
        deep_remove_from_path(path, new_config)

    return new_config


def restore_secret_placeholders(
    config: PartialMarimoConfig, previous: PartialMarimoConfig
) -> PartialMarimoConfig:
    """Restore schema-declared secrets from the selected source only."""
    missing = object()

    def restore(path: tuple[str, ...], value: Any, stored: Any) -> Any:
        if not path:
            if value == SECRET_PLACEHOLDER:
                if stored is missing:
                    raise ValueError(
                        "No secret exists in this source to preserve"
                    )
                return copy.deepcopy(stored)
            return value
        key, *remaining = path
        if key == "*":
            if isinstance(value, dict):
                return {
                    name: restore(
                        tuple(remaining),
                        item,
                        stored.get(name, missing)
                        if isinstance(stored, dict)
                        else missing,
                    )
                    for name, item in value.items()
                }
            if isinstance(value, list):
                return [
                    restore(
                        tuple(remaining),
                        item,
                        stored[index]
                        if isinstance(stored, list) and index < len(stored)
                        else missing,
                    )
                    for index, item in enumerate(value)
                ]
        elif isinstance(value, dict) and key in value:
            value[key] = restore(
                tuple(remaining),
                value[key],
                stored.get(key, missing)
                if isinstance(stored, dict)
                else missing,
            )
        return value

    restored = copy.deepcopy(config)
    for path in (("ai", "*", "api_key"), *_sensitive_paths(MarimoConfig)):
        restored = restore(path, restored, previous)
    return restored


T = TypeVar("T")


def remove_secret_placeholders(config: T) -> T:
    def deep_remove(obj: Any) -> Any:
        if isinstance(obj, dict):
            # Filter all keys with value SECRET_PLACEHOLDER
            return {
                k: deep_remove(v)
                for k, v in obj.items()
                if v != SECRET_PLACEHOLDER
            }  # type: ignore
        if isinstance(obj, list):
            return [deep_remove(v) for v in obj]  # type: ignore
        if obj == SECRET_PLACEHOLDER:
            return None
        return obj

    return deep_remove(copy.deepcopy(config))  # type: ignore
