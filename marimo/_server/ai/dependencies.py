# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import sys
from importlib import metadata
from pathlib import Path
from typing import TYPE_CHECKING, cast

from marimo._server.ai.ids import AiProviderId

if TYPE_CHECKING:
    from packaging.specifiers import SpecifierSet

_NATIVE_PROVIDER_EXTRAS = frozenset(
    (
        "anthropic",
        "bedrock",
        "bedrock-mantle",
        "cerebras",
        "cohere",
        "crusoe",
        "google",
        "groq",
        "huggingface",
        "mistral",
        "openrouter",
        "sentence-transformers",
        "snowflake",
        "typesafe",
        "voyageai",
        "xai",
        "zai",
    )
)
_PYDANTIC_AI = "pydantic-ai-slim"
_GITHUB_COPILOT_MIN_VERSION = "2.42.0"
_SOURCE_PYPROJECT = Path(__file__).parents[3] / "pyproject.toml"


def _recommended_requirements() -> list[str]:
    # A source checkout may run against another marimo's installed metadata.
    if _SOURCE_PYPROJECT.is_file():
        import tomllib

        with _SOURCE_PYPROJECT.open("rb") as file:
            project = tomllib.load(file).get("project", {})
        if project.get("name") == "marimo":
            return cast(
                "list[str]", project["optional-dependencies"]["recommended"]
            )
    return metadata.requires("marimo") or []


def _pydantic_ai_specifier() -> SpecifierSet:
    from packaging.requirements import Requirement

    for line in _recommended_requirements():
        requirement = Requirement(line)
        if requirement.name == _PYDANTIC_AI and (
            requirement.marker is None
            or requirement.marker.evaluate({"extra": "recommended"})
        ):
            return requirement.specifier
    raise RuntimeError(
        "marimo's recommended dependencies must declare pydantic-ai-slim."
    )


def get_missing_ai_requirement(provider: AiProviderId) -> str | None:
    from packaging.requirements import Requirement

    if provider == "google-cloud":
        extra = "google"
    else:
        extra = provider if provider in _NATIVE_PROVIDER_EXTRAS else "openai"
    bounds = _pydantic_ai_specifier()
    if provider == "github":
        bounds = bounds & f">={_GITHUB_COPILOT_MIN_VERSION}"
    install_requirement = f"{_PYDANTIC_AI}[{extra}]{bounds}"

    try:
        installed = metadata.distribution(_PYDANTIC_AI)
    except metadata.PackageNotFoundError:
        return install_requirement
    if not bounds.contains(installed.version):
        return install_requirement

    if extra not in (installed.metadata.get_all("Provides-Extra") or ()):
        # Older releases may have provided the provider through the OpenAI extra.
        extra = "openai"
        install_requirement = f"{_PYDANTIC_AI}[{extra}]{bounds}"

    for line in installed.requires or ():
        dependency = Requirement(line)
        if dependency.marker is not None and not any(
            dependency.marker.evaluate({"extra": active_extra})
            for active_extra in ("", extra)
        ):
            continue
        try:
            version = metadata.version(dependency.name)
        except metadata.PackageNotFoundError:
            return install_requirement
        if not dependency.specifier.contains(version, prereleases=True):
            return install_requirement
    return None


def loaded_versions_before_ai_install(
    requirements: dict[str, str],
) -> dict[str, str]:
    """Remember loaded distributions before an AI dependency install."""
    from packaging.requirements import InvalidRequirement, Requirement
    from packaging.utils import canonicalize_name

    for specifier in requirements:
        try:
            if canonicalize_name(Requirement(specifier).name) == _PYDANTIC_AI:
                break
        except InvalidRequirement:
            continue
    else:
        return {}

    names = {
        name
        for module, distributions in metadata.packages_distributions().items()
        if module in sys.modules
        for name in distributions
    }
    versions = {}
    for name in names:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
    return versions


def loaded_versions_changed(before: dict[str, str]) -> bool:
    for name, version in before.items():
        try:
            if metadata.version(name) != version:
                return True
        except metadata.PackageNotFoundError:
            return True
    return False
