# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import os
from functools import lru_cache
from typing import Any

from marimo import _loggers
from marimo._utils.xdg import marimo_config_path

LOGGER = _loggers.marimo_logger()

CONFIG_FILENAME = ".marimo.toml"


def drop_none_values(values: dict[str, Any]) -> None:
    """Remove null-valued keys in place because TOML cannot represent them."""
    for key in list(values):
        value = values[key]
        if value is None:
            del values[key]
        elif isinstance(value, dict):
            drop_none_values(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    drop_none_values(item)


def _is_parent(parent_path: str, child_path: str) -> bool:
    # Check if parent is actually a parent of child
    # paths must be real/absolute paths
    try:
        return os.path.commonpath([parent_path]) == os.path.commonpath(
            [parent_path, child_path]
        )
    except Exception:
        return False


def _check_directory_for_file(directory: str, filename: str) -> str | None:
    config_path = os.path.join(directory, filename)
    if os.path.isfile(config_path):
        return config_path
    return None


def get_or_create_user_config_path() -> str:
    """Find path of config file, or create it

    If no config file is found, one will be created under the proper XDG path
    (i.e. `~/.config/marimo` or `$XDG_CONFIG_HOME/marimo`)
    """
    try:
        current_config_path = get_user_config_path()
        if current_config_path:
            return current_config_path
    except OSError as e:
        # Handle OSError that can occur on Windows when os.path.realpath()
        # fails due to issues like deleted directory, permission problems,
        # UNC path issues, or special characters in path.
        # See https://github.com/marimo-team/marimo/issues/7502
        LOGGER.error(
            "Could not search for config file due to path error: %s. "
            "Falling back to XDG config path.",
            e,
        )

    # No config found or error occurred, create XDG config
    config_path = marimo_config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    # Create an empty file
    config_path.touch()
    return str(config_path)


@lru_cache(maxsize=1)
def get_user_config_path() -> str | None:
    """Find the XDG user config, falling back to `~/.marimo.toml`."""
    xdg_config_path = marimo_config_path()
    if xdg_config_path.is_file():
        return str(xdg_config_path)

    home = os.path.expanduser("~")
    if home != "~":
        return _check_directory_for_file(home, CONFIG_FILENAME)
    return None


def is_trusted_user_config_path(path: str) -> bool:
    """Whether `path` is a genuinely user-owned config location.

    Only the XDG config file and `~/.marimo.toml` in the home directory itself
    are user-owned. Files inside a project cannot establish trust.
    """
    try:
        real = os.path.realpath(path)
    except OSError:
        return False

    trusted: set[str] = set()
    try:
        trusted.add(os.path.realpath(str(marimo_config_path())))
    except OSError:
        pass
    home_expansion = os.path.expanduser("~")
    if home_expansion != "~":
        try:
            trusted.add(
                os.path.realpath(os.path.join(home_expansion, CONFIG_FILENAME))
            )
        except OSError:
            pass
    return real in trusted
