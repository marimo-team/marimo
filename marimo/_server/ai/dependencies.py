# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import sys
from importlib.metadata import (
    PackageNotFoundError,
    distribution,
    packages_distributions,
    version,
)

from marimo._dependencies.dependencies import get_marimo_extra_requirement
from marimo._server.ai.ids import AiProviderId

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

    declaration = get_marimo_extra_requirement("recommended", _PYDANTIC_AI)
    if declaration is None:
        raise RuntimeError(
            "Could not find pydantic-ai-slim in marimo's recommended package metadata. "
            "Install marimo or install the current checkout in editable mode."
        )

    if provider == "google-cloud":
        extra = "google"
    else:
        extra = provider if provider in _NATIVE_PROVIDER_EXTRAS else "openai"
    bounds = Requirement(declaration).specifier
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
            installed_version = version(dependency.name)
        except PackageNotFoundError:
            return install_requirement
        if not dependency.specifier.contains(
            installed_version, prereleases=True
        ):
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
