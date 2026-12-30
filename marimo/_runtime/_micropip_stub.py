# Copyright 2026 Marimo. All rights reserved.
"""Fallback for notebooks that use micropip outside of Pyodide."""

from __future__ import annotations

import sys

# Match micropip's public signatures even for arguments the fallback ignores.
# ruff: file-ignore[unused-function-parameter]


def _warn_uninstalled(prefix: str = "") -> None:
    sys.stderr.write(prefix + "micropip is only available in WASM notebooks.")


async def install(
    requirements: object,
    keep_going: bool = False,
    deps: bool = True,
    credentials: str | None = None,
    pre: bool = False,
    index_urls: object = None,
    *,
    constraints: object = None,
    reinstall: bool = False,
    verbose: bool = False,
) -> None:
    _warn_uninstalled(prefix=f"{requirements} was not installed: ")


def list() -> None:  # ruff: ignore[builtin-variable-shadowing]
    _warn_uninstalled()


def freeze() -> None:
    _warn_uninstalled()


def add_mock_package(
    name: str,
    version: str,
    *,
    modules: object = None,
    persistent: bool = False,
) -> None:
    _warn_uninstalled()


def list_mock_packages() -> None:
    _warn_uninstalled()


def remove_mock_package(name: str) -> None:
    _warn_uninstalled()


def uninstall(packages: object, *, verbose: bool = False) -> None:
    _warn_uninstalled()


def set_index_urls(urls: object) -> None:
    _warn_uninstalled()
