# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from email.message import Message
from importlib.metadata import PackageNotFoundError
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from marimo._dependencies.dependencies import get_marimo_extra_requirement
from marimo._server.ai.dependencies import (
    get_missing_ai_requirement,
    loaded_versions_before_ai_install,
    loaded_versions_changed,
)
from marimo._server.ai.ids import AiProviderId


def test_missing_pydantic_ai_offers_version_and_provider_extra() -> None:
    with patch(
        "marimo._server.ai.dependencies.distribution",
        side_effect=PackageNotFoundError,
    ):
        assert get_missing_ai_requirement(AiProviderId("google")) == (
            "pydantic-ai-slim[google]<3.0.0,>=2.34.0"
        )


def test_ai_install_uses_cached_marimo_requirement() -> None:
    get_marimo_extra_requirement.cache_clear()
    try:
        with (
            patch(
                "marimo._dependencies.dependencies.importlib.metadata.requires",
                return_value=[
                    "pydantic-ai-slim>=3.0.0",
                    "pydantic-ai-slim>=3.0.0; extra == 'other'",
                    "pydantic-ai-slim[openai]>=2.50.0,<3.0.0; extra == 'recommended'",
                ],
            ) as requires,
            patch(
                "marimo._server.ai.dependencies.distribution",
                side_effect=PackageNotFoundError,
            ),
        ):
            assert get_missing_ai_requirement(AiProviderId("google")) == (
                "pydantic-ai-slim[google]<3.0.0,>=2.50.0"
            )
            assert get_missing_ai_requirement(AiProviderId("openrouter")) == (
                "pydantic-ai-slim[openrouter]<3.0.0,>=2.50.0"
            )
        requires.assert_called_once_with("marimo")
    finally:
        get_marimo_extra_requirement.cache_clear()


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
