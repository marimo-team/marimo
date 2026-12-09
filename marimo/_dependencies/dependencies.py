# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import importlib.metadata
import importlib.util
import shutil
import sys
from dataclasses import dataclass
from functools import cached_property
from typing import TYPE_CHECKING, Literal

from marimo._dependencies.errors import (
    DependencyNotFoundError,
    ManyModulesNotFoundError,
)

if TYPE_CHECKING:
    from packaging.requirements import Requirement


@dataclass
class Dependency:
    pkg: str
    min_version: str | None = None
    max_version: str | None = None
    pkg_name_to_install: str | None = None

    def __post_init__(self) -> None:
        if self.pkg_name_to_install is None:
            self.pkg_name_to_install = self.pkg

    def has(self) -> bool:
        """Return True if the dependency is installed. For a more performant check, use imported()."""
        try:
            has_dep = importlib.util.find_spec(self.pkg) is not None
            if not has_dep:
                return False
        except (ModuleNotFoundError, importlib.metadata.PackageNotFoundError):
            # Could happen for nested imports (e.g. foo.bar)
            return False
        return True

    def has_at_version(
        self,
        *,
        min_version: str | None,
        max_version: str | None = None,
    ) -> bool:
        return self.has() and self._satisfies(min_version, max_version)

    def has_required_version(self) -> bool:
        return self.has() and self._satisfies(
            self.min_version, self.max_version
        )

    def _satisfies(
        self, min_version: str | None, max_version: str | None
    ) -> bool:
        if min_version is None and max_version is None:
            return True
        return (
            _version_mismatch(
                pkg=self.pkg,
                v=self.get_version(),
                min_v=min_version,
                max_v=max_version,
            )
            is None
        )

    def imported(self) -> bool:
        return self.pkg in sys.modules

    def require(self, why: str) -> None:
        """
        Raise an ModuleNotFoundError if the package is not installed.

        Args:
            why: A string of the form "for <reason>" that will be appended

        """
        if not self.has():
            message = f"{self.pkg} is required {why}."
            sys.stderr.write(message + "\n\n")

            # NOTE:
            # If this package is a subpackage (e.g. google.genai),
            # then we need to invalidate the importlib cache, otherwise Python
            # will still not be able to import it.
            #
            # This only happens in the marimo editor, and not the kernel.
            # And only happens for subpackages.
            # .require() is usually followed by an installation, so this is a fine
            # place to invalidate the cache.
            if "." in self.pkg:
                import importlib

                importlib.invalidate_caches()
                # https://docs.python.org/3/library/importlib.html#importlib.invalidate_caches
                # > This function should be called if any modules are created/installed while your
                # > program is running to guarantee all finders will notice the new module's existence.
                if self.pkg in sys.modules:
                    del sys.modules[self.pkg]

            # Including the `name` helps with auto-installations
            raise DependencyNotFoundError(
                message, name=self.pkg_name_to_install
            ) from None

        if not self._satisfies(self.min_version, self.max_version):
            version = self.get_version() or "an unknown version"
            sys.stderr.write(
                f"{self.pkg} {self.bounds()} is required {why}, "
                f"but {version} is installed. "
                "Some features may not work correctly.\n\n"
            )

    def require_at_version(
        self,
        why: str,
        *,
        min_version: str | None,
        max_version: str | None = None,
    ) -> None:
        self.require(why)
        self.require_version(min_version=min_version, max_version=max_version)

    def get_version(self) -> str | None:
        """Return the version in use: the imported module's, else the installed one."""
        return self._loaded_version() or self._installed_version()

    def installed_version(self) -> str | None:
        """Return the version on disk, which can differ from an imported one."""
        importlib.invalidate_caches()
        return self._installed_version()

    def _loaded_version(self) -> str | None:
        # An upgrade on disk doesn't replace a module that is already imported.
        version = getattr(sys.modules.get(self.pkg), "__version__", None)
        return version if isinstance(version, str) else None

    def _installed_version(self) -> str | None:
        for distribution in dict.fromkeys(
            (self._distribution_name(), self.pkg)
        ):
            try:
                return importlib.metadata.version(distribution)
            except importlib.metadata.PackageNotFoundError:
                continue
        try:
            return f"{__import__(self.pkg).__version__}"
        except (AttributeError, ImportError):
            # A broken install can fail to import; its version is unknown.
            return None

    def unmet_requirement(self) -> str | None:
        """Return the requirement to install if missing or out of range."""
        if not self.has():
            return self.pkg_name_to_install
        if self._satisfies(self.min_version, self.max_version):
            return None
        return self._requirement_with_bounds()

    @cached_property
    def _install_requirement(self) -> Requirement | None:
        from packaging.requirements import InvalidRequirement, Requirement

        try:
            return Requirement(self.pkg_name_to_install or self.pkg)
        except InvalidRequirement:
            return None

    def _distribution_name(self) -> str:
        requirement = self._install_requirement
        return requirement.name if requirement else self.pkg

    def _requirement_with_bounds(self) -> str:
        install_name = self.pkg_name_to_install or self.pkg
        requirement = self._install_requirement
        if requirement is not None and requirement.specifier:
            return install_name
        return f"{install_name}{self.bounds()}"

    def bounds(self) -> str:
        """Return the version range as a specifier, like `>=1.0,<2.0`."""
        return ",".join(
            [
                *([f">={self.min_version}"] if self.min_version else []),
                *([f"<{self.max_version}"] if self.max_version else []),
            ]
        )

    def require_version(
        self,
        min_version: str | None = None,
        max_version: str | None = None,
    ) -> None:
        mismatch = _version_mismatch(
            pkg=self.pkg,
            v=self.get_version(),
            min_v=min_version,
            max_v=max_version,
        )
        if mismatch is not None:
            raise RuntimeError(mismatch)


@dataclass(frozen=True)
class DependencyRequirement:
    """An installable package backed by one or more import checks."""

    package: str
    dependencies: tuple[Dependency, ...]

    @property
    def pkg_name_to_install(self) -> str:
        return self.package

    def has(self) -> bool:
        return all(dependency.has() for dependency in self.dependencies)

    def unmet_requirement(self) -> str | None:
        """Return the package to install if any dependency is unmet."""
        if all(
            dependency.has_required_version()
            for dependency in self.dependencies
        ):
            return None
        return self.package


DependencyLike = Dependency | DependencyRequirement


def _version_mismatch(
    *,
    pkg: str,
    v: str | None,
    min_v: str | None = None,
    max_v: str | None = None,
) -> str | None:
    """Describe how `v` violates the bounds, or return None if it satisfies them."""
    if min_v is None and max_v is None:
        return None
    if v is None:
        return f"Could not determine the installed version of {pkg}"

    from packaging import version

    try:
        parsed_v = version.parse(v)
    except version.InvalidVersion:
        # Custom builds can report versions we can't compare; trust them.
        return None
    if min_v is not None and parsed_v < version.parse(min_v):
        return f"Mismatched version of {pkg}: expected >={min_v}, got {v}"
    if max_v is not None and parsed_v >= version.parse(max_v):
        return f"Mismatched version of {pkg}: expected <{max_v}, got {v}"
    return None


class DependencyManager:
    """Utilities for checking the status of dependencies."""

    sympy = Dependency("sympy")
    pandas = Dependency("pandas")
    polars = Dependency("polars", min_version="1.9.0")
    ibis = Dependency("ibis")
    dotenv = Dependency("dotenv")
    numpy = Dependency("numpy")
    altair = Dependency("altair", min_version="5.3.0", max_version="7.0.0")
    duckdb = Dependency("duckdb", min_version="1.0.0")
    chdb = Dependency("chdb")
    clickhouse_connect = Dependency("clickhouse_connect")
    # pyproject's sqlglot floor picks compiled wheels; older versions still
    # work, and Pyodide bundles one.
    sqlglot = Dependency("sqlglot")
    pillow = Dependency("PIL")
    plotly = Dependency("plotly")
    bokeh = Dependency("bokeh")
    pyarrow = Dependency("pyarrow")
    pyiceberg = Dependency("pyiceberg")
    openai = Dependency("openai")
    matplotlib = Dependency("matplotlib")
    anywidget = Dependency("anywidget")
    traitlets = Dependency("traitlets")
    watchdog = Dependency("watchdog")
    ipython = Dependency("IPython")
    ipywidgets = Dependency("ipywidgets")
    nbformat = Dependency("nbformat", min_version="5.7.0")
    nbconvert = Dependency("nbconvert")
    playwright = Dependency("playwright")  # installed by nbconvert[webpdf]
    narwhals = Dependency("narwhals")
    ruff = Dependency("ruff")
    black = Dependency("black")
    geopandas = Dependency("geopandas")
    shapely = Dependency("shapely")
    pint = Dependency("pint")
    opentelemetry = Dependency("opentelemetry")
    anthropic = Dependency("anthropic")
    google_ai = Dependency("google.genai")
    groq = Dependency("groq")
    panel = Dependency("panel")
    holoviews = Dependency("holoviews")
    sqlalchemy = Dependency("sqlalchemy")
    pylsp = Dependency("pylsp")
    basedpyright = Dependency("basedpyright")
    ty = Dependency("ty")
    pyrefly = Dependency("pyrefly")
    pytest = Dependency("pytest")
    vegafusion = Dependency("vegafusion")
    vl_convert_python = Dependency("vl_convert")
    docstring_to_markdown = Dependency(
        "docstring_to_markdown", min_version="0.17.0"
    )
    tomlkit = Dependency("tomlkit")
    boto3 = Dependency("boto3")

    redshift_connector = Dependency("redshift_connector")
    starrocks = Dependency("starrocks")
    mcp = Dependency("mcp", min_version="2.0.0", max_version="3.0.0")
    pydantic_ai = Dependency(
        "pydantic_ai",
        min_version="2.34.0",
        max_version="3.0.0",
        pkg_name_to_install="pydantic-ai-slim",
    )
    pydantic = Dependency("pydantic")
    duckduckgo_search = Dependency("ddgs")  # For web search
    markdownify = Dependency("markdownify")  # For web fetch
    zmq = Dependency("zmq")  # pyzmq for sandbox IPC kernels
    torch = Dependency("torch")
    flax = Dependency("flax")
    weave = Dependency("weave")
    # Storage
    obstore = Dependency("obstore")
    fsspec = Dependency("fsspec")
    huggingface_hub = Dependency("huggingface_hub")
    cloudpathlib = Dependency("cloudpathlib")
    cryptography = Dependency("cryptography")

    @staticmethod
    def has(pkg: str) -> bool:
        """Return True if any lib is installed."""
        return Dependency(pkg).has()

    @staticmethod
    def imported(pkg: str) -> bool:
        """Return True if the lib has been imported.

        Can be much faster than 'has'.
        """
        return Dependency(pkg).imported()

    @staticmethod
    def which(pkg: str) -> bool:
        """
        Checks if a CLI command is installed.
        """
        return shutil.which(pkg) is not None

    @staticmethod
    def missing_packages(*dependencies: DependencyLike) -> list[str]:
        """Return requirements for missing or out-of-range dependencies."""
        missing: list[str] = []
        for dependency in dependencies:
            requirement = dependency.unmet_requirement()
            if requirement is not None and requirement not in missing:
                missing.append(requirement)
        return missing

    @staticmethod
    def require_many(
        why: str,
        *dependencies: DependencyLike,
        source: Literal["kernel", "server"],
    ) -> None:
        missing = DependencyManager.missing_packages(*dependencies)
        if missing:
            raise ManyModulesNotFoundError(
                missing,
                f"The following packages are required {why}: {', '.join(missing)}",
                source=source,
            )
