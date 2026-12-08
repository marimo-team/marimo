# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from importlib import metadata

from marimo._server.ai.ids import AiProviderId

_PROVIDER_EXTRAS = {
    "anthropic": "anthropic",
    "bedrock": "bedrock",
    "google": "google",
}
_PYDANTIC_AI = "pydantic-ai-slim"
_MIN_VERSION = "2.34.0"
_COPILOT_MIN_VERSION = "2.42.0"


def get_missing_ai_requirement(provider: AiProviderId) -> str | None:
    from packaging.requirements import Requirement

    extra = _PROVIDER_EXTRAS.get(provider, "openai")
    minimum = _COPILOT_MIN_VERSION if provider == "github" else _MIN_VERSION
    install_requirement = f"{_PYDANTIC_AI}[{extra}]>={minimum},<3.0.0"

    try:
        installed = metadata.distribution(_PYDANTIC_AI)
    except metadata.PackageNotFoundError:
        return install_requirement
    requirement = Requirement(install_requirement)
    if not requirement.specifier.contains(installed.version):
        return install_requirement

    for line in installed.requires or ():
        dependency = Requirement(line)
        if (
            dependency.marker is None
            or dependency.marker.evaluate({"extra": ""})
            or not dependency.marker.evaluate({"extra": extra})
        ):
            continue
        try:
            version = metadata.version(dependency.name)
        except metadata.PackageNotFoundError:
            return install_requirement
        if not dependency.specifier.contains(version, prereleases=True):
            return install_requirement
    return None
