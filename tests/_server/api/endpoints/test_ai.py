# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.exceptions import HTTPException

from marimo._config.config_schema import MarimoConfig
from marimo._config.types import CopilotMode
from marimo._messaging.notification import MissingPackageAlertNotification
from marimo._server.ai.completion_output import (
    CELL_COMPLETION_DATA_TYPE,
    NOTEBOOK_CELLS_COMPLETION_DATA_TYPE,
    CellCompletion,
    NotebookCellsCompletion,
)
from marimo._server.ai.ids import AiProviderId
from marimo._server.ai.prompts import (
    FIM_MIDDLE_TAG,
    FIM_PREFIX_TAG,
    FIM_SUFFIX_TAG,
)
from marimo._server.ai.tools.types import ToolCallResult
from marimo._server.ai.tracing import SpanInfo
from marimo._server.api.endpoints.ai import (
    _missing_mcp_dependencies_message,
    get_provider_config,
    resolve_completion_messages,
)
from marimo._server.models.completion import AiCompletionRequest
from tests._server.conftest import get_session_config_manager
from tests._server.mocks import token_header, with_session

if TYPE_CHECKING:
    from pathlib import Path

    from starlette.testclient import TestClient

SESSION_ID = "session-123"
HEADERS = {
    "Marimo-Session-Id": SESSION_ID,
    **token_header("fake-token"),
}


def _custom_provider_config(api_key: str, dotenvs: list[str]) -> MarimoConfig:
    return MarimoConfig.from_dict(
        {
            "ai": {
                "models": {"chat_model": "gateway/custom-model"},
                "custom_providers": {
                    "gateway": {
                        "api_key": api_key,
                        "base_url": "https://gateway.example.com/v1",
                    }
                },
            },
            "runtime": {"dotenv": dotenvs},
        }
    )


def test_get_provider_config_resolves_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CUSTOM_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("CUSTOM_API_KEY=dotenv-key", encoding="utf-8")
    config = _custom_provider_config("env:CUSTOM_API_KEY", [str(env_file)])

    provider_config = get_provider_config("gateway/custom-model", config)

    assert provider_config.api_key == "dotenv-key"


def test_get_provider_config_prefers_environment_over_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CUSTOM_API_KEY", "environment-key")
    env_file = tmp_path / ".env"
    env_file.write_text("CUSTOM_API_KEY=dotenv-key", encoding="utf-8")
    config = _custom_provider_config("env:CUSTOM_API_KEY", [str(env_file)])

    provider_config = get_provider_config("gateway/custom-model", config)

    assert provider_config.api_key == "environment-key"


def test_get_provider_config_rejects_missing_environment_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MISSING_API_KEY", raising=False)
    config = _custom_provider_config("env:MISSING_API_KEY", [])

    with pytest.raises(HTTPException) as exc_info:
        get_provider_config("gateway/custom-model", config)

    assert exc_info.value.status_code == 400
    assert "'MISSING_API_KEY' is not set" in str(exc_info.value.detail)


def test_get_provider_config_resolves_default_dotenv_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text("OPENAI_API_KEY=dotenv-key", encoding="utf-8")
    config = MarimoConfig.from_dict(
        {"ai": {"open_ai": {}}, "runtime": {"dotenv": [str(env_file)]}}
    )

    provider_config = get_provider_config("openai/gpt-4o", config)

    assert provider_config.api_key == "dotenv-key"


# Anthropic
@dataclass
class TextDelta:
    text: str


# Anthropic
@dataclass
class RawContentBlockDeltaEvent:
    delta: TextDelta


# OpenAI
@dataclass
class Delta:
    content: str


# OpenAI
@dataclass
class Choice:
    delta: Delta
    finish_reason: str | None = None


# OpenAI
@dataclass
class FakeChoices:
    choices: list[Choice]


def _create_messages(prompt: str) -> list[dict[str, Any]]:
    return [
        {
            "role": "user",
            "content": prompt,
            "parts": [
                {"type": "text", "text": prompt},
                {
                    "type": "file",
                    "mediaType": "text/csv",
                    "url": "data:text/csv;base64,R29vZGJ5ZQ==",
                },
            ],
        },
    ]


def _mock_stream_completion_response() -> Any:
    from starlette.responses import StreamingResponse

    async def mock_stream() -> Any:
        yield b"import pandas as pd"

    return StreamingResponse(
        content=mock_stream(),
        media_type="text/event-stream",
    )


def _assert_completion_prompt_in_messages(
    mock_stream_completion: Any, prompt: str
) -> None:
    mock_stream_completion.assert_called_once()
    messages = mock_stream_completion.call_args.kwargs["messages"]
    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    assert messages[0]["parts"][0]["text"] == prompt


@with_session(SESSION_ID)
def test_completion_offers_to_install_missing_provider_dependencies(
    client: TestClient,
) -> None:
    requirement = "pydantic-ai-slim[google]>=2.34.0,<3.0.0"
    config = MarimoConfig.from_dict(
        {"ai": {"models": {"edit_model": "google/gemini-2.5-flash"}}}
    )
    with (
        patch.object(
            get_session_config_manager(client),
            "get_config",
            return_value=config,
        ),
        patch(
            "marimo._server.ai.providers.get_missing_ai_requirement",
            return_value=requirement,
        ) as check,
        patch("marimo._server.errors.send_message_to_consumer") as notify,
    ):
        response = client.post(
            "/api/ai/completion",
            headers=HEADERS,
            json={
                "prompt": "Create a dataframe",
                "code": "",
                "includeOtherCode": "",
                "language": "python",
            },
        )

    assert response.status_code == 500, response.text
    assert response.json() == {
        "detail": f"AI assistance requires {requirement}."
    }
    check.assert_called_once_with(AiProviderId("google"))
    notify.assert_called_once()
    assert notify.call_args.kwargs["consumer_id"] == SESSION_ID
    assert notify.call_args.kwargs[
        "operation"
    ] == MissingPackageAlertNotification(
        packages=[requirement], isolated=True, source="server"
    )


@pytest.mark.requires("openai", "pydantic_ai")
class TestOpenAiEndpoints:
    @staticmethod
    @with_session(SESSION_ID)
    def test_completion_without_token(
        client: TestClient,
    ) -> None:
        user_config_manager = get_session_config_manager(client)

        with patch.object(
            user_config_manager,
            "get_config",
            return_value=_no_openai_config(),
        ):
            response = client.post(
                "/api/ai/completion",
                headers=HEADERS,
                json={
                    "prompt": "Help me create a dataframe",
                    "includeOtherCode": "",
                    "code": "",
                },
            )
        assert response.status_code == 400, response.text
        assert response.json() == {
            "detail": "OpenAI API key not configured. Go to Settings > AI to configure."
        }

    @staticmethod
    @with_session(SESSION_ID)
    @patch(
        "marimo._server.ai.providers.OpenAIProvider.stream_structured_completion"
    )
    def test_completion_without_code(
        client: TestClient, mock_stream_completion: Any
    ) -> None:
        user_config_manager = get_session_config_manager(client)

        mock_stream_completion.return_value = (
            _mock_stream_completion_response()
        )

        with patch.object(
            user_config_manager,
            "get_config",
            return_value=_openai_config(),
        ):
            response = client.post(
                "/api/ai/completion",
                headers=HEADERS,
                json={
                    "prompt": "Help me create a dataframe",
                    "includeOtherCode": "",
                    "code": "",
                },
            )
            assert response.status_code == 200, response.text
            _assert_completion_prompt_in_messages(
                mock_stream_completion, "Help me create a dataframe"
            )
            kwargs = mock_stream_completion.call_args.kwargs
            assert kwargs["output_type"] is CellCompletion
            assert kwargs["data_type"] == CELL_COMPLETION_DATA_TYPE

    @staticmethod
    @with_session(SESSION_ID)
    @patch(
        "marimo._server.ai.providers.OpenAIProvider.stream_structured_completion"
    )
    def test_completion_with_ui_messages(
        client: TestClient, mock_stream_completion: Any
    ) -> None:
        user_config_manager = get_session_config_manager(client)
        mock_stream_completion.return_value = (
            _mock_stream_completion_response()
        )

        with patch.object(
            user_config_manager,
            "get_config",
            return_value=_openai_config(),
        ):
            response = client.post(
                "/api/ai/completion",
                headers=HEADERS,
                json={
                    "prompt": "",
                    "includeOtherCode": "",
                    "code": "",
                    "uiMessages": _create_messages("Create two cells"),
                },
            )

        assert response.status_code == 200, response.text
        kwargs = mock_stream_completion.call_args.kwargs
        assert kwargs["output_type"] is NotebookCellsCompletion
        assert kwargs["data_type"] == NOTEBOOK_CELLS_COMPLETION_DATA_TYPE

    @staticmethod
    @with_session(SESSION_ID)
    @patch(
        "marimo._server.ai.providers.OpenAIProvider.stream_structured_completion"
    )
    def test_completion_with_code(
        client: TestClient, mock_stream_completion: Any
    ) -> None:
        user_config_manager = get_session_config_manager(client)

        mock_stream_completion.return_value = (
            _mock_stream_completion_response()
        )

        with patch.object(
            user_config_manager,
            "get_config",
            return_value=_openai_config(),
        ):
            response = client.post(
                "/api/ai/completion",
                headers=HEADERS,
                json={
                    "prompt": "Help me create a dataframe",
                    "code": "<rewrite_this>import pandas as pd</rewrite_this>",
                    "includeOtherCode": "",
                },
            )
            assert response.status_code == 200, response.text
            _assert_completion_prompt_in_messages(
                mock_stream_completion, "Help me create a dataframe"
            )

    @staticmethod
    @with_session(SESSION_ID)
    @patch(
        "marimo._server.ai.providers.OpenAIProvider.stream_structured_completion"
    )
    def test_completion_with_custom_model(
        client: TestClient, mock_stream_completion: Any
    ) -> None:
        user_config_manager = get_session_config_manager(client)

        mock_stream_completion.return_value = (
            _mock_stream_completion_response()
        )

        with patch.object(
            user_config_manager,
            "get_config",
            return_value=_openai_config_custom_model(),
        ):
            response = client.post(
                "/api/ai/completion",
                headers=HEADERS,
                json={
                    "prompt": "Help me create a dataframe",
                    "code": "<rewrite_this>import pandas as pd</rewrite_this>",
                    "includeOtherCode": "",
                },
            )
            assert response.status_code == 200, response.text
            mock_stream_completion.assert_called_once()

    @staticmethod
    @with_session(SESSION_ID)
    @patch(
        "marimo._server.ai.providers.OpenAIProvider.stream_structured_completion"
    )
    def test_completion_with_custom_base_url(
        client: TestClient, mock_stream_completion: Any
    ) -> None:
        user_config_manager = get_session_config_manager(client)

        mock_stream_completion.return_value = (
            _mock_stream_completion_response()
        )

        with patch.object(
            user_config_manager,
            "get_config",
            return_value=_openai_config_custom_base_url(),
        ):
            response = client.post(
                "/api/ai/completion",
                headers=HEADERS,
                json={
                    "prompt": "Help me create a dataframe",
                    "code": "<rewrite_this>import pandas as pd</rewrite_this>",
                    "includeOtherCode": "",
                },
            )
            assert response.status_code == 200, response.text
            mock_stream_completion.assert_called_once()

    @staticmethod
    @with_session(SESSION_ID)
    @patch("marimo._server.ai.providers.OpenAIProvider.completion")
    def test_inline_completion(
        client: TestClient, mock_completion: Any
    ) -> None:
        user_config_manager = get_session_config_manager(client)

        # Mock completion to return a string
        mock_completion.return_value = "df = pd.DataFrame()"

        with patch.object(
            user_config_manager, "get_config", return_value=_openai_config()
        ):
            response = client.post(
                "/api/ai/inline_completion",
                headers=HEADERS,
                json={
                    "prefix": "import pandas as pd\n",
                    "suffix": "\ndf.head()",
                    "language": "python",
                },
            )
            assert response.status_code == 200, response.text
            # Verify completion was called
            mock_completion.assert_called_once()
            # Assert the messages contain FIM format
            call_kwargs = mock_completion.call_args.kwargs
            assert call_kwargs["thinking"] is False
            messages = call_kwargs["messages"]
            assert len(messages) == 1
            # Verify FIM format is used
            assert messages[0].parts[0].text == (
                f"{FIM_PREFIX_TAG}import pandas as pd\n"
                f"{FIM_SUFFIX_TAG}\ndf.head()"
                f"{FIM_MIDDLE_TAG}"
            )

    @staticmethod
    @with_session(SESSION_ID)
    def test_inline_completion_without_token(
        client: TestClient,
    ) -> None:
        user_config_manager = get_session_config_manager(client)

        with patch.object(
            user_config_manager, "get_config", return_value=_no_openai_config()
        ):
            response = client.post(
                "/api/ai/inline_completion",
                headers=HEADERS,
                json={
                    "prefix": "import pandas as pd\n",
                    "suffix": "\ndf.head()",
                    "language": "python",
                },
            )
        assert response.status_code == 400, response.text
        assert response.json() == {
            "detail": "OpenAI API key not configured. Go to Settings > AI to configure."
        }

    @staticmethod
    @with_session(SESSION_ID)
    @patch("marimo._server.ai.providers.OpenAIProvider.completion")
    def test_inline_completion_different_language(
        client: TestClient, mock_completion: Any
    ) -> None:
        user_config_manager = get_session_config_manager(client)

        # Mock completion to return a string
        mock_completion.return_value = "SELECT 1;"

        with patch.object(
            user_config_manager, "get_config", return_value=_openai_config()
        ):
            response = client.post(
                "/api/ai/inline_completion",
                headers=HEADERS,
                json={
                    "prefix": "SELECT 1;",
                    "suffix": "\nSELECT 2;",
                    "language": "sql",
                },
            )
            assert response.status_code == 200, response.text
            # Verify completion was called
            mock_completion.assert_called_once()
            # Assert the system prompt mentions SQL
            call_kwargs = mock_completion.call_args.kwargs
            assert "sql" in call_kwargs["system_prompt"].lower()


@pytest.mark.requires("anthropic", "pydantic_ai")
class TestAnthropicAiEndpoints:
    @staticmethod
    @with_session(SESSION_ID)
    def test_anthropic_completion_without_token(
        client: TestClient,
    ) -> None:
        user_config_manager = get_session_config_manager(client)

        with patch.object(
            user_config_manager,
            "get_config",
            return_value=_no_anthropic_config(),
        ):
            response = client.post(
                "/api/ai/completion",
                headers=HEADERS,
                json={
                    "prompt": "Help me create a dataframe",
                    "includeOtherCode": "",
                    "code": "",
                },
            )
        assert response.status_code == 400, response.text
        assert response.json() == {
            "detail": "Anthropic API key not configured. Go to Settings > AI to configure."
        }

    @staticmethod
    @with_session(SESSION_ID)
    @patch(
        "marimo._server.ai.providers.AnthropicProvider.stream_structured_completion"
    )
    def test_anthropic_completion_with_code(
        client: TestClient, stream_completion_mock: Any
    ) -> None:
        user_config_manager = get_session_config_manager(client)

        stream_completion_mock.return_value = (
            _mock_stream_completion_response()
        )

        with patch.object(
            user_config_manager, "get_config", return_value=_anthropic_config()
        ):
            response = client.post(
                "/api/ai/completion",
                headers=HEADERS,
                json={
                    "prompt": "Help me create a dataframe",
                    "code": "<rewrite_this>import pandas as pd</rewrite_this>",
                    "includeOtherCode": "",
                },
            )
            assert response.status_code == 200, response.text
            _assert_completion_prompt_in_messages(
                stream_completion_mock, "Help me create a dataframe"
            )

    @staticmethod
    @with_session(SESSION_ID)
    @patch(
        "marimo._server.ai.providers.AnthropicProvider.completion",
        return_value=AsyncMock(),
    )
    def test_anthropic_inline_completion(
        client: TestClient, completion_mock: Any
    ) -> None:
        user_config_manager = get_session_config_manager(client)

        # Mock completion to return a string
        completion_mock.return_value = "df = pd.DataFrame()"

        with patch.object(
            user_config_manager, "get_config", return_value=_anthropic_config()
        ):
            response = client.post(
                "/api/ai/inline_completion",
                headers=HEADERS,
                json={
                    "prefix": "import pandas as pd\n",
                    "suffix": "\ndf.head()",
                    "language": "python",
                },
            )
            assert response.status_code == 200, response.text
            completion_mock.assert_called_once()
            call_kwargs = completion_mock.call_args.kwargs
            messages = call_kwargs["messages"]
            assert len(messages) == 1
            assert messages[0].parts[0].text == (
                f"{FIM_PREFIX_TAG}import pandas as pd\n"
                f"{FIM_SUFFIX_TAG}\ndf.head()"
                f"{FIM_MIDDLE_TAG}"
            )


@pytest.mark.requires("google_ai", "pydantic_ai")
class TestGoogleAiEndpoints:
    @staticmethod
    @with_session(SESSION_ID)
    @patch(
        "marimo._server.ai.providers.GoogleProvider.stream_structured_completion"
    )
    def test_google_ai_completion_with_code(
        client: TestClient, stream_completion_mock: Any
    ) -> None:
        user_config_manager = get_session_config_manager(client)

        stream_completion_mock.return_value = (
            _mock_stream_completion_response()
        )

        config = MarimoConfig.from_dict(
            {
                "ai": {
                    "open_ai": {"model": "gemini-1.5-pro"},
                    "google": {"api_key": "fake-key"},
                    "models": {
                        "autocomplete_model": "google/gemini-1.5-pro-for-inline-completion",
                    },
                },
            }
        )

        with patch.object(
            user_config_manager, "get_config", return_value=config
        ):
            response = client.post(
                "/api/ai/completion",
                headers=HEADERS,
                json={
                    "prompt": "Help me create a dataframe",
                    "code": "<rewrite_this>import pandas as pd</rewrite_this>",
                    "includeOtherCode": "",
                },
            )
            assert response.status_code == 200, response.text
            _assert_completion_prompt_in_messages(
                stream_completion_mock, "Help me create a dataframe"
            )

    @staticmethod
    @with_session(SESSION_ID)
    def test_google_ai_completion_without_token(
        client: TestClient,
    ) -> None:
        from marimo._server.ai.providers import PydanticProvider

        user_config_manager = get_session_config_manager(client)

        mock_provider = AsyncMock(spec=PydanticProvider)
        mock_provider.stream_structured_completion.return_value = (
            _mock_stream_completion_response()
        )

        config = MarimoConfig.from_dict(
            {
                "ai": {
                    "open_ai": {"model": "gemini-1.5-pro"},
                    "google": {"api_key": ""},
                },
            }
        )

        with (
            patch.object(
                user_config_manager, "get_config", return_value=config
            ),
            patch(
                "marimo._server.api.endpoints.ai.get_completion_provider",
                return_value=mock_provider,
            ),
        ):
            response = client.post(
                "/api/ai/completion",
                headers=HEADERS,
                json={
                    "prompt": "Help me create a dataframe",
                    "includeOtherCode": "",
                    "code": "",
                },
            )

        assert response.status_code == 200, response.text
        _assert_completion_prompt_in_messages(
            mock_provider.stream_structured_completion,
            "Help me create a dataframe",
        )

    @staticmethod
    @with_session(SESSION_ID)
    @patch("marimo._server.ai.providers.GoogleProvider.completion")
    def test_google_ai_inline_completion(
        client: TestClient, completion_mock: Any
    ) -> None:
        user_config_manager = get_session_config_manager(client)

        # Mock completion to return a string
        completion_mock.return_value = "df = pd.DataFrame()"

        with patch.object(
            user_config_manager, "get_config", return_value=_google_ai_config()
        ):
            response = client.post(
                "/api/ai/inline_completion",
                headers=HEADERS,
                json={
                    "prefix": "import pandas as pd\n",
                    "suffix": "\ndf.head()",
                    "language": "python",
                },
            )
            assert response.status_code == 200, response.text
            # Assert the prompt it was called with
            completion_mock.assert_called_once()
            call_kwargs = completion_mock.call_args.kwargs
            assert call_kwargs["enable_capabilities"] is False
            messages = call_kwargs["messages"]
            assert len(messages) == 1
            assert messages[0].parts[0].text == (
                f"{FIM_PREFIX_TAG}import pandas as pd\n"
                f"{FIM_SUFFIX_TAG}\ndf.head()"
                f"{FIM_MIDDLE_TAG}"
            )


def _openai_config() -> MarimoConfig:
    return MarimoConfig.from_dict(
        {
            "ai": {
                "open_ai": {
                    "api_key": "fake-api",
                    "model": "openai/some-openai-model",
                },
                "models": {
                    "autocomplete_model": "gpt-marimo-for-inline-completion",
                },
            },
        }
    )


def _openai_config_custom_model():
    return MarimoConfig.from_dict(
        {
            "ai": {
                "open_ai": {
                    "api_key": "fake-api",
                    "model": "gpt-marimo",
                },
                "models": {
                    "autocomplete_model": "gpt-marimo-for-inline-completion",
                },
            },
        }
    )


def _openai_config_custom_base_url():
    return MarimoConfig.from_dict(
        {
            "ai": {
                "open_ai": {
                    "api_key": "fake-api",
                    "base_url": "https://my-openai-instance.com",
                    "model": "openai/some-openai-model-with-base-url",
                },
                "models": {
                    "autocomplete_model": "gpt-marimo-for-inline-completion",
                },
            },
        }
    )


def _no_openai_config():
    return MarimoConfig.from_dict(
        {
            "ai": {
                "open_ai": {"api_key": "", "model": ""},
                "models": {
                    "autocomplete_model": "gpt-marimo-for-inline-completion",
                },
            },
        }
    )


def _no_anthropic_config():
    return MarimoConfig.from_dict(
        {
            "ai": {
                "open_ai": {"model": "claude-3.5"},
                "anthropic": {"api_key": ""},
                "models": {
                    "autocomplete_model": "claude-3.5-for-inline-completion",
                },
            },
        }
    )


def _anthropic_config():
    return MarimoConfig.from_dict(
        {
            "ai": {
                "open_ai": {"model": "claude-3.5"},
                "anthropic": {"api_key": "fake-key"},
                "models": {
                    "autocomplete_model": "anthropic/claude-3.5-for-inline-completion",
                },
            },
        }
    )


def _google_ai_config():
    return MarimoConfig.from_dict(
        {
            "ai": {
                "open_ai": {"model": "gemini-1.5-pro"},
                "google": {"api_key": "fake-key"},
                "models": {
                    "autocomplete_model": "google/gemini-1.5-pro-for-inline-completion",
                },
            },
        }
    )


@pytest.mark.requires("openai", "pydantic_ai")
@pytest.mark.parametrize("mode", [None, "manual", "ask", "agent"])
def test_chat_without_code(
    client: TestClient, temp_marimo_file: str, mode: CopilotMode | None
) -> None:
    @with_session(SESSION_ID)
    @patch("marimo._server.ai.providers.OpenAIProvider.stream_completion")
    def check_chat(client: TestClient, mock_stream_completion: Any) -> None:
        user_config_manager = get_session_config_manager(client)
        config = _openai_config()
        if mode is not None:
            config.ai.mode = mode

        # Create a mock StreamingResponse
        from starlette.responses import StreamingResponse

        async def mock_stream():
            yield b"Hello, how can I help you?"

        mock_response = StreamingResponse(
            content=mock_stream(),
            media_type="text/event-stream",
        )
        mock_stream_completion.return_value = mock_response

        with patch.object(
            user_config_manager, "get_config", return_value=config
        ):
            response = client.post(
                "/api/ai/chat",
                headers=HEADERS,
                json={
                    "messages": _create_messages("Hello"),
                    "uiMessages": _create_messages("Hello"),
                    "model": "gpt-4-turbo",
                    "variables": [],
                    "includeOtherCode": "",
                    "context": {},
                    "id": "123",
                    "options": {"webSearch": True},
                },
            )
            assert response.status_code == 200, response.text
            # Verify stream_completion was called
            mock_stream_completion.assert_called_once()
            assert mock_stream_completion.call_args.kwargs[
                "stream_options"
            ].span_info == SpanInfo(
                endpoint="chat",
                model="gpt-4-turbo",
                mode="agent" if mode == "agent" else "ask",
                session_id=SESSION_ID,
            )
            assert (
                mock_stream_completion.call_args.kwargs["enable_capabilities"]
                is True
            )

    check_chat(client, temp_marimo_file)


@pytest.mark.requires("openai", "pydantic_ai")
@with_session(SESSION_ID)
@patch("marimo._server.ai.providers.OpenAIProvider.stream_completion")
def test_chat_with_code(
    client: TestClient, mock_stream_completion: Any
) -> None:
    user_config_manager = get_session_config_manager(client)
    messages = _create_messages("Help me create a dataframe")
    messages[0]["parts"].insert(
        0,
        {
            "type": "data-marimo-notebook",
            "data": {
                "sessionId": SESSION_ID,
                "cellIds": ["a"],
                "cells": [{"id": "a", "code": "import pandas as pd"}],
            },
        },
    )

    # Create a mock StreamingResponse
    from starlette.responses import StreamingResponse

    async def mock_stream():
        yield b"import pandas as pd"

    mock_response = StreamingResponse(
        content=mock_stream(),
        media_type="text/event-stream",
    )
    mock_stream_completion.return_value = mock_response

    with patch.object(
        user_config_manager, "get_config", return_value=_openai_config()
    ):
        response = client.post(
            "/api/ai/chat",
            headers=HEADERS,
            json={
                "uiMessages": messages,
                "model": "gpt-4-turbo",
                "variables": [],
                "context": {},
                "id": "123",
            },
        )
        assert response.status_code == 200, response.text
        # Verify stream_completion was called
        mock_stream_completion.assert_called_once()
        kwargs = mock_stream_completion.call_args.kwargs
        assert kwargs["messages"] == messages
        assert "import pandas as pd" not in kwargs["system_prompt"]
        assert SESSION_ID not in kwargs["system_prompt"]
        assert (
            mock_stream_completion.call_args.kwargs["enable_capabilities"]
            is False
        )


def _openai_config_code_mode() -> MarimoConfig:
    config = _openai_config()
    config.ai.mode = "code_mode"
    return config


@pytest.mark.requires("openai", "pydantic_ai")
@with_session(SESSION_ID)
@patch("marimo._server.ai.providers.OpenAIProvider.stream_completion")
@patch("marimo._server.ai.providers.OpenAIProvider.stream_completion_harness")
def test_chat_code_mode_routes_to_harness(
    client: TestClient,
    mock_harness: MagicMock,
    mock_stream_completion: MagicMock,
) -> None:
    """In code mode the chat endpoint routes to the code-mode harness
    (which can execute code) instead of the plain completion stream."""
    user_config_manager = get_session_config_manager(client)

    from starlette.responses import StreamingResponse

    async def mock_stream():
        yield b"done"

    mock_harness.return_value = StreamingResponse(
        content=mock_stream(),
        media_type="text/event-stream",
    )

    with patch.object(
        user_config_manager,
        "get_config",
        return_value=_openai_config_code_mode(),
    ):
        response = client.post(
            "/api/ai/chat",
            headers=HEADERS,
            json={
                "messages": _create_messages("Add a cell"),
                "uiMessages": _create_messages("Add a cell"),
                "model": "gpt-4-turbo",
                "variables": [],
                "includeOtherCode": "",
                "context": {},
                "id": "123",
                "options": {"webSearch": True},
            },
        )

    assert response.status_code == 200, response.text
    mock_harness.assert_called_once()
    mock_stream_completion.assert_not_called()

    # The harness receives the live session and the assembled system prompt
    # (which embeds the marimo-pair skill; building it also exercises the
    # skill-loading path).
    kwargs = mock_harness.call_args.kwargs
    assert kwargs["session"] is not None
    assert kwargs["enable_capabilities"] is True
    assert "how to work with marimo" in kwargs["system_prompt"]


# Tool invocation tests (provider-agnostic)
class TestInvokeToolEndpoint:
    """Tests for the /invoke_tool endpoint."""

    @staticmethod
    @with_session(SESSION_ID)
    @patch("marimo._server.api.endpoints.ai.get_tool_manager")
    def test_invoke_tool_success(
        client: TestClient, mock_get_tool_manager: Any
    ) -> None:
        """Test successful tool invocation."""

        # Mock the tool manager and its response
        mock_tool_manager = MagicMock()
        mock_get_tool_manager.return_value = mock_tool_manager

        # Mock successful tool result as a coroutine
        async def mock_invoke_tool(
            _tool_name: str, _arguments: dict
        ) -> ToolCallResult:
            return ToolCallResult(
                tool_name="test_tool",
                result={
                    "message": "Tool executed successfully",
                    "data": [1, 2, 3],
                },
                error=None,
            )

        mock_tool_manager.invoke_tool = mock_invoke_tool

        response = client.post(
            "/api/ai/invoke_tool",
            headers=HEADERS,
            json={
                "toolName": "test_tool",
                "arguments": {"param1": "value1", "param2": 42},
            },
        )

        assert response.status_code == 200, response.text
        response_data = response.json()

        # Verify response structure
        assert response_data["success"] is True
        assert response_data["toolName"] == "test_tool"
        assert response_data["result"] == {
            "message": "Tool executed successfully",
            "data": [1, 2, 3],
        }
        assert response_data["error"] is None

    @staticmethod
    @with_session(SESSION_ID)
    @patch("marimo._server.api.endpoints.ai.get_tool_manager")
    def test_invoke_tool_with_error(
        client: TestClient, mock_get_tool_manager: Any
    ) -> None:
        """Test tool invocation with error."""

        # Mock the tool manager and its response
        mock_tool_manager = MagicMock()
        mock_get_tool_manager.return_value = mock_tool_manager

        # Mock tool result with error as a coroutine
        async def mock_invoke_tool(
            _tool_name: str, _arguments: dict
        ) -> ToolCallResult:
            return ToolCallResult(
                tool_name="failing_tool",
                result=None,
                error="Tool execution failed: Invalid parameter",
            )

        mock_tool_manager.invoke_tool = mock_invoke_tool

        response = client.post(
            "/api/ai/invoke_tool",
            headers=HEADERS,
            json={
                "toolName": "failing_tool",
                "arguments": {"invalid_param": "bad_value"},
            },
        )

        assert response.status_code == 200, response.text
        response_data = response.json()

        # Verify response structure for error case
        assert response_data["success"] is False
        assert response_data["toolName"] == "failing_tool"
        assert response_data["result"] is None
        assert (
            response_data["error"]
            == "Tool execution failed: Invalid parameter"
        )

    @staticmethod
    @with_session(SESSION_ID)
    @patch("marimo._server.api.endpoints.ai.get_tool_manager")
    def test_invoke_tool_not_found(
        client: TestClient, mock_get_tool_manager: Any
    ) -> None:
        """Test tool invocation when tool doesn't exist."""

        # Mock the tool manager and its response
        mock_tool_manager = MagicMock()
        mock_get_tool_manager.return_value = mock_tool_manager

        # Mock tool result for non-existent tool as a coroutine
        async def mock_invoke_tool(
            _tool_name: str, _arguments: dict
        ) -> ToolCallResult:
            return ToolCallResult(
                tool_name="nonexistent_tool",
                result=None,
                error="Tool 'nonexistent_tool' not found. Available tools: get_server_debug_info",
            )

        mock_tool_manager.invoke_tool = mock_invoke_tool

        response = client.post(
            "/api/ai/invoke_tool",
            headers=HEADERS,
            json={"toolName": "nonexistent_tool", "arguments": {}},
        )

        assert response.status_code == 200, response.text
        response_data = response.json()

        # Verify response structure for not found case
        assert response_data["success"] is False
        assert response_data["toolName"] == "nonexistent_tool"
        assert response_data["result"] is None
        assert "not found" in response_data["error"]

    @staticmethod
    @with_session(SESSION_ID)
    @patch("marimo._server.api.endpoints.ai.get_tool_manager")
    def test_invoke_tool_validation_error(
        client: TestClient, mock_get_tool_manager: Any
    ) -> None:
        """Test tool invocation with validation error."""

        # Mock the tool manager and its response
        mock_tool_manager = MagicMock()
        mock_get_tool_manager.return_value = mock_tool_manager

        # Mock tool result with validation error as a coroutine
        async def mock_invoke_tool(
            _tool_name: str, _arguments: dict
        ) -> ToolCallResult:
            return ToolCallResult(
                tool_name="test_tool",
                result=None,
                error="Invalid arguments for tool 'test_tool': Missing required parameter 'required_param'",
            )

        mock_tool_manager.invoke_tool = mock_invoke_tool

        response = client.post(
            "/api/ai/invoke_tool",
            headers=HEADERS,
            json={
                "toolName": "test_tool",
                "arguments": {"optional_param": "value"},
            },
        )

        assert response.status_code == 200, response.text
        response_data = response.json()

        # Verify response structure for validation error
        assert response_data["success"] is False
        assert response_data["toolName"] == "test_tool"
        assert response_data["result"] is None
        assert "Invalid arguments" in response_data["error"]
        assert "required_param" in response_data["error"]

    @staticmethod
    @with_session(SESSION_ID)
    @patch("marimo._server.api.endpoints.ai.get_tool_manager")
    def test_invoke_tool_complex_arguments(
        client: TestClient, mock_get_tool_manager: Any
    ) -> None:
        """Test tool invocation with complex argument types."""

        # Mock the tool manager and its response
        mock_tool_manager = MagicMock()
        mock_get_tool_manager.return_value = mock_tool_manager

        # Mock successful tool result with complex data as a coroutine
        async def mock_invoke_tool(
            _tool_name: str, _arguments: dict
        ) -> ToolCallResult:
            return ToolCallResult(
                tool_name="complex_tool",
                result={
                    "processed_data": [
                        {"id": 1, "value": "a"},
                        {"id": 2, "value": "b"},
                    ],
                    "summary": {"total": 2, "success": True},
                    "metadata": {"timestamp": "2024-01-01T00:00:00Z"},
                },
                error=None,
            )

        mock_tool_manager.invoke_tool = mock_invoke_tool

        complex_args = {
            "string_param": "test string",
            "number_param": 42,
            "boolean_param": True,
            "array_param": [1, 2, 3, "four"],
            "object_param": {
                "nested_string": "nested value",
                "nested_number": 3.14,
                "nested_array": ["a", "b", "c"],
            },
        }

        response = client.post(
            "/api/ai/invoke_tool",
            headers=HEADERS,
            json={"toolName": "complex_tool", "arguments": complex_args},
        )

        assert response.status_code == 200, response.text
        response_data = response.json()

        # Verify response structure
        assert response_data["success"] is True
        assert response_data["toolName"] == "complex_tool"
        assert "processed_data" in response_data["result"]
        assert "summary" in response_data["result"]
        assert "metadata" in response_data["result"]
        assert response_data["error"] is None

    @staticmethod
    @with_session(SESSION_ID)
    def test_invoke_tool_without_session(client: TestClient) -> None:
        """Test tool invocation without valid session."""
        response = client.post(
            "/api/ai/invoke_tool",
            headers={
                "Authorization": "Bearer fake-token"
            },  # No session header
            json={"toolName": "test_tool", "arguments": {}},
        )

        # Should fail without proper session
        assert response.status_code in [400, 401, 403], response.text


class TestMCPEndpoints:
    """Tests for MCP status and refresh endpoints."""

    @staticmethod
    @with_session(SESSION_ID)
    def test_mcp_status(client: TestClient) -> None:
        """Test MCP status endpoint returns error when dependencies not installed."""
        response = client.get(
            "/api/ai/mcp/status",
            headers=HEADERS,
        )

        assert response.status_code == 200, response.text
        data = response.json()

        # Should have required fields
        assert "status" in data
        assert "servers" in data
        # Will likely error due to missing dependencies or no config
        assert data["status"] in ["ok", "partial", "error"]

    @staticmethod
    @with_session(SESSION_ID)
    def test_mcp_refresh(client: TestClient) -> None:
        """Test MCP refresh endpoint returns error when dependencies not installed."""
        response = client.post(
            "/api/ai/mcp/refresh",
            headers=HEADERS,
        )

        assert response.status_code == 200, response.text
        data = response.json()

        # Should have required fields
        assert "success" in data
        assert "servers" in data
        # Will likely fail due to missing dependencies or no config
        assert isinstance(data["success"], bool)

    @staticmethod
    @with_session(SESSION_ID)
    @patch("marimo._server.api.endpoints.ai.get_tool_manager")
    def test_invoke_tool_empty_arguments(
        client: TestClient, mock_get_tool_manager: Any
    ) -> None:
        """Test tool invocation with empty arguments."""

        # Mock the tool manager and its response
        mock_tool_manager = MagicMock()
        mock_get_tool_manager.return_value = mock_tool_manager

        # Mock successful tool result with empty arguments
        async def mock_invoke_tool(
            tool_name: str, _arguments: dict
        ) -> ToolCallResult:
            return ToolCallResult(
                tool_name=tool_name,
                result={"message": "Tool executed with empty args"},
                error=None,
            )

        mock_tool_manager.invoke_tool = mock_invoke_tool

        response = client.post(
            "/api/ai/invoke_tool",
            headers=HEADERS,
            json={
                "toolName": "test_tool",
                "arguments": {},  # Empty arguments
            },
        )

        assert response.status_code == 200, response.text
        data = response.json()
        assert data["toolName"] == "test_tool"
        assert data["result"]["message"] == "Tool executed with empty args"
        assert data["error"] is None

    @staticmethod
    @with_session(SESSION_ID)
    @patch("marimo._server.api.endpoints.ai.get_mcp_client")
    def test_mcp_status_states(
        client: TestClient, mock_get_client: Any
    ) -> None:
        """Test MCP status returns correct state based on server statuses."""
        from marimo._server.ai.mcp import MCPServerStatus

        mock_client = MagicMock()
        mock_get_client.return_value = mock_client

        # Test partial: some connected, some failed
        mock_client.get_all_server_statuses.return_value = {
            "server1": MCPServerStatus.CONNECTED,
            "server2": MCPServerStatus.ERROR,
        }
        response = client.get("/api/ai/mcp/status", headers=HEADERS)
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "partial"
        assert "server2" in data["error"]

        # Test error: all failed
        mock_client.get_all_server_statuses.return_value = {
            "server1": MCPServerStatus.ERROR,
            "server2": MCPServerStatus.DISCONNECTED,
        }
        response = client.get("/api/ai/mcp/status", headers=HEADERS)
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "error"


def test_resolve_completion_messages_from_prompt() -> None:
    body = AiCompletionRequest(
        prompt="edit this",
        include_other_code="",
        code="x = 1",
    )
    messages, support_multiple_cells = resolve_completion_messages(body)
    assert support_multiple_cells is False
    assert len(messages) == 1
    assert messages[0]["parts"][0]["text"] == "edit this"


def test_resolve_completion_messages_from_ui_messages() -> None:
    ui_messages = _create_messages("hello")
    body = AiCompletionRequest(
        prompt="ignored",
        include_other_code="",
        code="",
        ui_messages=ui_messages,
    )
    messages, support_multiple_cells = resolve_completion_messages(body)
    assert support_multiple_cells is True
    assert messages == ui_messages


@pytest.mark.parametrize(
    ("endpoint", "body", "expected_session_id"),
    [
        (
            "chat",
            {"includeOtherCode": "", "uiMessages": [], "id": "chat-1"},
            "chat-1",
        ),
        (
            "chat",
            {"includeOtherCode": "", "uiMessages": []},
            f"{SESSION_ID}:chat",
        ),
        (
            "completion",
            {"includeOtherCode": "", "code": "", "prompt": "", "id": "edit-1"},
            "edit-1",
        ),
        (
            "completion",
            {"includeOtherCode": "", "code": "", "prompt": ""},
            f"{SESSION_ID}:completion",
        ),
        (
            "inline_completion",
            {"prefix": "", "suffix": ""},
            f"{SESSION_ID}:inline_completion",
        ),
    ],
)
def test_ai_endpoints_forward_conversation_id(
    client: TestClient,
    temp_marimo_file: str,
    endpoint: str,
    body: dict[str, Any],
    expected_session_id: str,
) -> None:
    @with_session(SESSION_ID)
    def check_endpoint(client: TestClient) -> None:
        user_config_manager = get_session_config_manager(client)
        provider = MagicMock()
        provider.stream_completion = AsyncMock(
            return_value=_mock_stream_completion_response()
        )
        provider.stream_structured_completion = AsyncMock(
            return_value=_mock_stream_completion_response()
        )
        provider.completion = AsyncMock(return_value="pass")
        with (
            patch.object(
                user_config_manager,
                "get_config",
                return_value=_openai_config(),
            ),
            patch(
                "marimo._server.api.endpoints.ai.get_completion_provider",
                return_value=provider,
            ) as factory,
        ):
            response = client.post(
                f"/api/ai/{endpoint}", headers=HEADERS, json=body
            )

        assert response.status_code == 200, response.text
        assert factory.call_args.kwargs["session_id"] == expected_session_id

    check_endpoint(client, temp_marimo_file)


def test_missing_mcp_dependencies_message() -> None:
    with (
        patch(
            "marimo._cli.install_hints.infer_package_manager",
            return_value="uv",
        ),
        patch(
            "marimo._cli.install_hints._is_uv_project_context",
            return_value=True,
        ),
        patch("marimo._cli.install_hints.is_windows", return_value=False),
    ):
        assert _missing_mcp_dependencies_message() == (
            "Missing dependencies. Install with: uv add 'marimo[mcp]'"
        )
