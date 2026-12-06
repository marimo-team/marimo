# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import Literal


class DependencyNotFoundError(ModuleNotFoundError):
    """
    Raised by `Dependency.require`; `name` is the package to install,
    not the module that failed to import.
    """


class ManyModulesNotFoundError(ModuleNotFoundError):
    """
    Raised when multiple modules are not found.
    """

    package_names: list[str]
    source: Literal["kernel", "server"]

    def __init__(
        self,
        package_names: list[str],
        msg: str,
        source: Literal["kernel", "server"],
    ) -> None:
        self.package_names = package_names
        self.source = source
        super().__init__(msg)
