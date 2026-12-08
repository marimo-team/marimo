# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import importlib.metadata
import importlib.util
import shutil
import sys
from dataclasses import dataclass
from functools import cache
from typing import Literal

from marimo._dependencies.errors import ManyModulesNotFoundError


@cache
def get_marimo_extra_requirement(extra: str, package: str) -> str | None:
    """Return the declared requirement for a package enabled by a marimo extra."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    try:
        requirements = importlib.metadata.requires("marimo") or ()
    except importlib.metadata.PackageNotFoundError:
        return None

    package_name = canonicalize_name(package)
    for declaration in requirements:
        requirement = Requirement(declaration)
        marker = requirement.marker
        if (
            canonicalize_name(requirement.name) == package_name
            and marker is not None
            and marker.evaluate({"extra": extra})
            and not marker.evaluate({"extra": ""})
        ):
            return declaration
    return None


@dataclass
class Dependency:
    pkg: str
    min_version: str | None = None
    max_version: str | None = None
    pkg_name_to_install: str | None = None

    def __post_init__(self) -> None:
        if self.pkg_name_to_install is None:
            self.pkg_name_to_install = self.pkg

    def has(self, quiet: bool = False) -> bool:
        """Return True if the dependency is installed. For a more performant check, use imported()."""
        try:
            has_dep = importlib.util.find_spec(self.pkg) is not None
            if not has_dep:
                return False
        except (ModuleNotFoundError, importlib.metadata.PackageNotFoundError):
            # Could happen for nested imports (e.g. foo.bar)
            return False

        if not quiet and (self.min_version or self.max_version):
            self.warn_if_mismatch_version(self.min_version, self.max_version)
        return True

    def has_at_version(
        self,
        *,
        min_version: str | None,
        max_version: str | None = None,
        quiet: bool = False,
    ) -> bool:
        if not self.has(quiet=quiet):
            return False
        return _version_check(
            pkg=self.pkg,
            v=self.get_version(),
            min_v=min_version,
            max_v=max_version,
            quiet=quiet,
        )

    def has_required_version(self, quiet: bool = False) -> bool:
        return self.has_at_version(
            min_version=self.min_version,
            max_version=self.max_version,
            quiet=quiet,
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
            raise ModuleNotFoundError(
                message, name=self.pkg_name_to_install
            ) from None

    def require_at_version(
        self,
        why: str,
        *,
        min_version: str | None,
        max_version: str | None = None,
    ) -> None:
        self.require(why)

        _version_check(
            pkg=self.pkg,
            v=self.get_version(),
            min_v=min_version,
            max_v=max_version,
            raise_error=True,
        )

    def get_version(self) -> str | None:
        try:
            return importlib.metadata.version(self.pkg)
        except importlib.metadata.PackageNotFoundError:
            try:
                return f"{__import__(self.pkg).__version__}"
            except AttributeError:
                return None

    def warn_if_mismatch_version(
        self,
        min_version: str | None = None,
        max_version: str | None = None,
    ) -> bool:
        return _version_check(
            pkg=self.pkg,
            v=self.get_version(),
            min_v=min_version,
            max_v=max_version,
            raise_error=False,
        )

    def require_version(
        self,
        min_version: str | None = None,
        max_version: str | None = None,
    ) -> None:
        _version_check(
            pkg=self.pkg,
            v=self.get_version(),
            min_v=min_version,
            max_v=max_version,
            raise_error=True,
        )


@dataclass(frozen=True)
class DependencyRequirement:
    """An installable package backed by one or more import checks."""

    package: str
    dependencies: tuple[Dependency, ...]

    @property
    def pkg_name_to_install(self) -> str:
        return self.package

    def has(self, quiet: bool = False) -> bool:
        return all(
            dependency.has(quiet=quiet) for dependency in self.dependencies
        )


DependencyLike = Dependency | DependencyRequirement


def _version_check(
    *,
    pkg: str,
    v: str | None,
    min_v: str | None = None,
    max_v: str | None = None,
    raise_error: bool = False,
    quiet: bool = False,
) -> bool:
    if v is None:
        return False

    if min_v is None and max_v is None:
        return True

    from packaging import version

    parsed_min_version = version.parse(min_v) if min_v else None
    parsed_max_version = version.parse(max_v) if max_v else None
    parsed_v = version.parse(v)

    if parsed_min_version is not None and parsed_v < parsed_min_version:
        msg = f"Mismatched version of {pkg}: expected >={min_v}, got {v}"
        if raise_error:
            raise RuntimeError(msg)
        if not quiet:
            sys.stderr.write(f"{msg}. Some features may not work correctly.")
        return False

    if parsed_max_version is not None and parsed_v >= parsed_max_version:
        msg = f"Mismatched version of {pkg}: expected <{max_v}, got {v}"
        if raise_error:
            raise RuntimeError(msg)
        if not quiet:
            sys.stderr.write(f"{msg}. Some features may not work correctly.")
        return False

    return True


class DependencyManager:
    """Utilities for checking the status of dependencies."""

    sympy = Dependency("sympy")
    pandas = Dependency("pandas")
    polars = Dependency("polars")
    ibis = Dependency("ibis")
    dotenv = Dependency("dotenv")
    numpy = Dependency("numpy")
    altair = Dependency("altair", min_version="5.3.0", max_version="7.0.0")
    duckdb = Dependency("duckdb")
    chdb = Dependency("chdb")
    clickhouse_connect = Dependency("clickhouse_connect")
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
    nbformat = Dependency("nbformat")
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
        "pydantic_ai", pkg_name_to_install="pydantic-ai-slim"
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
        """Return installable package names for missing dependencies."""
        missing: list[str] = []
        for dependency in dependencies:
            package = dependency.pkg_name_to_install
            if (
                not dependency.has()
                and package is not None
                and package not in missing
            ):
                missing.append(package)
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
