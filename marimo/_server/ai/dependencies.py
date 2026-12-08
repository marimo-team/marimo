# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import sys
from importlib.metadata import (
    PackageNotFoundError,
    distribution,
    packages_distributions,
    requires,
    version,
)

from marimo._server.ai.ids import AiProviderId

# The AI SDK compatibility check compares this with marimo[recommended].
PYDANTIC_AI_VERSION_RANGE = ">=2.34.0,<3.0.0"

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


def get_missing_ai_requirement(provider: AiProviderId) -> str | None:
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet

    if provider in {"google-cloud", "google-interactions", "google-decisions"}:
        extra = "google"
    else:
        extra = provider if provider in _NATIVE_PROVIDER_EXTRAS else "openai"
    bounds = SpecifierSet(PYDANTIC_AI_VERSION_RANGE)
    if provider == "github":
        bounds = bounds & f">={_GITHUB_COPILOT_MIN_VERSION}"
    install_requirement = f"{_PYDANTIC_AI}[{extra}]{bounds}"

    try:
        installed = distribution(_PYDANTIC_AI)
    except PackageNotFoundError:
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
            if not dependency.specifier.contains(
                version(dependency.name), prereleases=True
            ):
                return install_requirement
            if (
                dependency.name == "pydantic"
                and not _pydantic_core_is_compatible()
            ):
                return install_requirement
        except PackageNotFoundError:
            return install_requirement
    return None


def _pydantic_core_is_compatible() -> bool:
    from packaging.requirements import Requirement

    # Pydantic checks the exact pydantic-core version when it imports.
    for line in requires("pydantic") or ():
        dependency = Requirement(line)
        if dependency.name != "pydantic-core" or (
            dependency.marker is not None
            and not dependency.marker.evaluate({"extra": ""})
        ):
            continue
        if not dependency.specifier.contains(
            version(dependency.name), prereleases=True
        ):
            return False
    return True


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
        for module, distributions in packages_distributions().items()
        if module in sys.modules
        for name in distributions
    }
    versions = {}
    for name in names:
        try:
            versions[name] = version(name)
        except PackageNotFoundError:
            continue
    return versions


def loaded_versions_changed(before: dict[str, str]) -> bool:
    for name, previous_version in before.items():
        try:
            if version(name) != previous_version:
                return True
        except PackageNotFoundError:
            return True
    return False
