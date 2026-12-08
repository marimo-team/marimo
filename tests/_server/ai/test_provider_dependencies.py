# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from email.message import Message
from importlib.metadata import PackageNotFoundError
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from marimo._server.ai.dependencies import (
    get_missing_ai_requirement,
    loaded_versions_before_ai_install,
    loaded_versions_changed,
)
from marimo._server.ai.ids import AiProviderId


@pytest.mark.parametrize(
    "provider",
    ["google", "google-cloud", "google-interactions", "google-decisions"],
)
def test_missing_pydantic_ai_offers_install_without_marimo_metadata(
    provider: str,
) -> None:
    with (
        patch(
            "importlib.metadata.requires",
            side_effect=PackageNotFoundError("marimo"),
        ),
        patch(
            "marimo._server.ai.dependencies.distribution",
            side_effect=PackageNotFoundError("pydantic-ai-slim"),
        ),
    ):
        assert get_missing_ai_requirement(AiProviderId(provider)) == (
            "pydantic-ai-slim[google]<3.0.0,>=2.34.0"
        )


@pytest.mark.parametrize(
    ("sdk_version", "expected"),
    [
        (None, "pydantic-ai-slim[openai]<3.0.0,>=2.34.0"),
        ("1.109.1", "pydantic-ai-slim[openai]<3.0.0,>=2.34.0"),
        ("3.48.0", None),
    ],
)
def test_checks_dependencies_for_selected_extra(
    sdk_version: str | None, expected: str | None
) -> None:
    package_metadata = Message()
    package_metadata["Provides-Extra"] = "openai"
    package_metadata["Provides-Extra"] = "anthropic"
    installed = SimpleNamespace(
        version="2.66.0",
        metadata=package_metadata,
        requires=[
            "openai>=3.31.0; extra == 'openai'",
            "anthropic>=1.15.0; extra == 'anthropic'",
        ],
    )
    sdk_version_or_error = sdk_version or PackageNotFoundError("openai")
    with (
        patch(
            "marimo._server.ai.dependencies.distribution",
            return_value=installed,
        ),
        patch(
            "marimo._server.ai.dependencies.version",
            side_effect=[sdk_version_or_error],
        ) as version,
    ):
        assert get_missing_ai_requirement(AiProviderId("openai")) == expected
    version.assert_called_once_with("openai")


def test_incompatible_pydantic_core_offers_dependency_repair() -> None:
    installed = SimpleNamespace(
        version="2.66.0",
        metadata=Message(),
        requires=["pydantic>=2.12"],
    )
    with (
        patch(
            "marimo._server.ai.dependencies.distribution",
            return_value=installed,
        ),
        patch(
            "marimo._server.ai.dependencies.requires",
            return_value=["pydantic-core==2.46.3"],
        ),
        patch(
            "marimo._server.ai.dependencies.version",
            side_effect={
                "pydantic": "2.13.3",
                "pydantic-core": "2.50.4",
            }.__getitem__,
        ),
    ):
        assert get_missing_ai_requirement(AiProviderId("openai")) == (
            "pydantic-ai-slim[openai]<3.0.0,>=2.34.0"
        )


@pytest.mark.parametrize(
    ("provider", "missing", "expected"),
    [
        ("openrouter", "tiktoken", None),
        ("openrouter", "pydantic-graph", "openrouter"),
        ("groq", "groq", "groq"),
    ],
)
def test_checks_core_and_native_provider_requirements(
    provider: str, missing: str, expected: str | None
) -> None:
    package_metadata = Message()
    for extra in ("openai", "openrouter", "groq"):
        package_metadata["Provides-Extra"] = extra
    installed = SimpleNamespace(
        version="2.66.0",
        metadata=package_metadata,
        requires=[
            "pydantic-graph==2.66.0",
            "openai>=3.31.0; extra == 'openrouter'",
            "tiktoken>=0.12.0; extra == 'openai'",
            "groq>=0.25.0; extra == 'groq'",
            "unsupported-package; python_version < '3.0'",
        ],
    )
    versions = {"openai": "3.48.0", "pydantic-graph": "2.66.0"}

    def get_version(name: str) -> str:
        if name == missing:
            raise PackageNotFoundError(name)
        return versions[name]

    with (
        patch(
            "marimo._server.ai.dependencies.distribution",
            return_value=installed,
        ),
        patch(
            "marimo._server.ai.dependencies.version",
            side_effect=get_version,
        ),
    ):
        assert get_missing_ai_requirement(AiProviderId(provider)) == (
            f"pydantic-ai-slim[{expected}]<3.0.0,>=2.34.0"
            if expected is not None
            else None
        )


def test_detects_upgraded_distributions_already_loaded_on_the_server() -> None:
    versions = {"pytest": "8.0.0", "unloaded-test-distribution": "1.0.0"}
    with (
        patch(
            "marimo._server.ai.dependencies.packages_distributions",
            return_value={
                "pytest": ["pytest"],
                "unloaded_test_module": ["unloaded-test-distribution"],
            },
        ),
        patch(
            "marimo._server.ai.dependencies.version",
            side_effect=versions.__getitem__,
        ),
    ):
        assert loaded_versions_before_ai_install({"pytest": ""}) == {}
        before = loaded_versions_before_ai_install(
            {"pydantic-ai-slim[openrouter]>=2.34.0,<3.0.0": ""}
        )
        assert before == {"pytest": "8.0.0"}
        versions["unloaded-test-distribution"] = "2.0.0"
        assert not loaded_versions_changed(before)
        versions["pytest"] = "9.0.0"
        assert loaded_versions_changed(before)
