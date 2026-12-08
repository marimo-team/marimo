# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from marimo._server.ai.dependencies import get_missing_ai_requirement
from marimo._server.ai.ids import AiProviderId


def test_missing_pydantic_ai_offers_version_and_provider_extra() -> None:
    with patch(
        "marimo._server.ai.dependencies.metadata.distribution",
        side_effect=PackageNotFoundError,
    ):
        assert get_missing_ai_requirement(AiProviderId("google")) == (
            "pydantic-ai-slim[google]>=2.34.0,<3.0.0"
        )


@pytest.mark.parametrize(
    ("sdk_version", "expected"),
    [
        (None, "pydantic-ai-slim[openai]>=2.34.0,<3.0.0"),
        ("1.109.1", "pydantic-ai-slim[openai]>=2.34.0,<3.0.0"),
        ("3.48.0", None),
    ],
)
def test_checks_only_sdk_dependencies_for_selected_extra(
    sdk_version: str | None, expected: str | None
) -> None:
    installed = SimpleNamespace(
        version="2.66.0",
        requires=[
            "openai>=3.31.0; extra == 'openai'",
            "anthropic>=1.15.0; extra == 'anthropic'",
        ],
    )
    sdk_version_or_error = sdk_version or PackageNotFoundError("openai")
    with (
        patch(
            "marimo._server.ai.dependencies.metadata.distribution",
            return_value=installed,
        ),
        patch(
            "marimo._server.ai.dependencies.metadata.version",
            side_effect=[sdk_version_or_error],
        ) as version,
    ):
        assert (
            get_missing_ai_requirement(AiProviderId("openrouter")) == expected
        )
    version.assert_called_once_with("openai")
