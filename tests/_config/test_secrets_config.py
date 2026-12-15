from __future__ import annotations

import copy
from typing import Annotated, Any

import pytest
from msgspec import Meta

from marimo._config.config import PartialMarimoConfig
from marimo._config.config_schema import MarimoConfig
from marimo._config.schema_utils import Config
from marimo._config.secrets import (
    SECRET_PLACEHOLDER,
    redact_secrets,
    redact_secrets_partial,
    remove_secret_placeholders,
)


class _CredentialsConfig(Config, kw_only=True):
    token: Annotated[str | None, Meta(extra={"sensitive": True})] = None
    label: str = ""


class _SettingsConfig(Config, kw_only=True):
    entries: list[_CredentialsConfig]
    providers: dict[str, _CredentialsConfig] | None = None


class _ElementSettingsConfig(Config, kw_only=True):
    tokens: dict[str, Annotated[str | None, Meta(extra={"sensitive": True})]]
    entries: list[Annotated[str | None, Meta(extra={"sensitive": True})]]
    nested: list[
        dict[str, Annotated[str | None, Meta(extra={"sensitive": True})]]
    ]


def test_redact_typed_config() -> None:
    config = MarimoConfig.from_dict(
        {
            "ai": {
                "open_ai": {"api_key": "openai-secret"},
                "custom_providers": {
                    "gateway": {
                        "api_key": "gateway-secret",
                        "base_url": "https://example.com",
                    }
                },
                "bedrock": {
                    "aws_access_key_id": "access-key",
                    "aws_secret_access_key": "secret-key",
                },
            },
            "server": {"session_secret": "session-secret"},
            "runtime": {"dotenv": [".env"]},
            "signing": {"private_key_path": "private.pem"},
        }
    )
    original = config.to_dict()
    expected = config.to_dict()
    expected["ai"]["open_ai"]["api_key"] = SECRET_PLACEHOLDER
    expected["ai"]["custom_providers"]["gateway"]["api_key"] = (
        SECRET_PLACEHOLDER
    )
    expected["ai"]["bedrock"]["aws_access_key_id"] = SECRET_PLACEHOLDER
    expected["ai"]["bedrock"]["aws_secret_access_key"] = SECRET_PLACEHOLDER
    expected["server"]["session_secret"] = SECRET_PLACEHOLDER
    expected["signing"]["private_key_path"] = SECRET_PLACEHOLDER
    del expected["runtime"]["dotenv"]

    redacted = redact_secrets(config)

    assert isinstance(redacted, MarimoConfig)
    assert redacted.to_dict() == expected
    assert config.to_dict() == original


def test_mask_secrets() -> None:
    config = PartialMarimoConfig(
        ai={
            "open_ai": {"api_key": "super_secret"},
            "anthropic": {"api_key": "anthropic_secret"},
            "google": {"api_key": "google_secret"},
            "github": {"api_key": "github_secret"},
            "openrouter": {"api_key": "openrouter_secret"},
            "bedrock": {
                "aws_access_key_id": "bedrock_access_key_id",
                "aws_secret_access_key": "bedrock_secret_access_key",
            },
        },
        runtime={
            "dotenv": [".env"],
        },
    )
    assert config["ai"]["open_ai"]["api_key"] == "super_secret"
    assert config["ai"]["anthropic"]["api_key"] == "anthropic_secret"
    assert config["ai"]["google"]["api_key"] == "google_secret"
    assert config["ai"]["github"]["api_key"] == "github_secret"
    assert config["ai"]["openrouter"]["api_key"] == "openrouter_secret"
    assert (
        config["ai"]["bedrock"]["aws_access_key_id"] == "bedrock_access_key_id"
    )
    assert (
        config["ai"]["bedrock"]["aws_secret_access_key"]
        == "bedrock_secret_access_key"
    )

    new_config = redact_secrets_partial(config)
    assert "dotenv" not in new_config["runtime"]
    assert config["runtime"]["dotenv"] == [".env"]
    assert new_config["ai"]["open_ai"]["api_key"] == SECRET_PLACEHOLDER
    assert new_config["ai"]["anthropic"]["api_key"] == SECRET_PLACEHOLDER
    assert new_config["ai"]["google"]["api_key"] == SECRET_PLACEHOLDER
    assert new_config["ai"]["github"]["api_key"] == SECRET_PLACEHOLDER
    assert new_config["ai"]["openrouter"]["api_key"] == SECRET_PLACEHOLDER
    assert (
        new_config["ai"]["bedrock"]["aws_access_key_id"] == SECRET_PLACEHOLDER
    )
    assert (
        new_config["ai"]["bedrock"]["aws_secret_access_key"]
        == SECRET_PLACEHOLDER
    )

    # Ensure the original config is not modified
    assert config["ai"]["open_ai"]["api_key"] == "super_secret"
    assert config["ai"]["anthropic"]["api_key"] == "anthropic_secret"
    assert config["ai"]["google"]["api_key"] == "google_secret"
    assert config["ai"]["github"]["api_key"] == "github_secret"
    assert config["ai"]["openrouter"]["api_key"] == "openrouter_secret"
    assert (
        config["ai"]["bedrock"]["aws_access_key_id"] == "bedrock_access_key_id"
    )
    assert (
        config["ai"]["bedrock"]["aws_secret_access_key"]
        == "bedrock_secret_access_key"
    )


def test_mask_secrets_list() -> None:
    config = PartialMarimoConfig(
        ai={"open_ai": [{"api_key": "super_secret"}]},
    )
    assert config["ai"]["open_ai"][0]["api_key"] == "super_secret"
    new_config = redact_secrets_partial(config)
    assert new_config["ai"]["open_ai"][0]["api_key"] == SECRET_PLACEHOLDER

    # Ensure the original config is not modified
    assert config["ai"]["open_ai"][0]["api_key"] == "super_secret"


def test_mask_secrets_empty() -> None:
    config = PartialMarimoConfig(
        ai={
            "open_ai": {"model": "davinci"},
            "google": {},
            "anthropic": {},
            "openrouter": {},
        },
        runtime={
            "dotenv": [],
        },
    )
    assert config["ai"]["open_ai"]["model"] == "davinci"

    new_config = redact_secrets_partial(config)
    assert new_config["ai"]["open_ai"]["model"] == "davinci"
    # Not added until the key is present
    assert "api_key" not in new_config["ai"]["open_ai"]
    assert "api_key" not in new_config["ai"]["google"]
    assert "api_key" not in new_config["ai"]["anthropic"]
    assert "api_key" not in new_config["ai"]["openrouter"]
    # Ensure the original config is not modified
    assert config["ai"]["open_ai"]["model"] == "davinci"

    # Not added when key is ""
    config["ai"]["open_ai"]["api_key"] = ""
    config["ai"]["google"]["api_key"] = ""
    config["ai"]["anthropic"]["api_key"] = ""
    config["ai"]["openrouter"]["api_key"] = ""
    new_config = redact_secrets_partial(config)
    assert new_config["ai"]["open_ai"]["api_key"] == ""
    assert new_config["ai"]["google"]["api_key"] == ""
    assert new_config["ai"]["anthropic"]["api_key"] == ""
    assert new_config["ai"]["openrouter"]["api_key"] == ""
    # Ensure the original config is not modified
    assert config["ai"]["open_ai"]["api_key"] == ""
    assert config["ai"]["google"]["api_key"] == ""
    assert config["ai"]["anthropic"]["api_key"] == ""
    assert config["ai"]["openrouter"]["api_key"] == ""


def test_mask_secrets_non_dict_values() -> None:
    """redact_secrets must not crash when a secret path hits a non-dict value.

    A malformed/partial config can place a non-dict where redact_secrets expects
    to recurse into a dict. `bedrock=None` previously raised TypeError and
    `custom_providers="oops"` raised AttributeError; valid providers must still
    be masked.
    """
    config = PartialMarimoConfig(
        ai={
            "open_ai": {"api_key": "super_secret"},
            "bedrock": None,
            "custom_providers": "oops",
        },
    )
    new_config = redact_secrets_partial(config)
    assert new_config["ai"]["open_ai"]["api_key"] == SECRET_PLACEHOLDER
    assert new_config["ai"]["bedrock"] is None
    assert new_config["ai"]["custom_providers"] == "oops"


def test_remove_secret_placeholders() -> None:
    config = PartialMarimoConfig(
        ai={
            "open_ai": {"api_key": SECRET_PLACEHOLDER},
            "google": {"api_key": SECRET_PLACEHOLDER},
            "anthropic": {"api_key": SECRET_PLACEHOLDER},
            "openrouter": {"api_key": SECRET_PLACEHOLDER},
        },
    )
    assert config["ai"]["open_ai"]["api_key"] == SECRET_PLACEHOLDER
    assert config["ai"]["google"]["api_key"] == SECRET_PLACEHOLDER
    assert config["ai"]["anthropic"]["api_key"] == SECRET_PLACEHOLDER
    assert config["ai"]["openrouter"]["api_key"] == SECRET_PLACEHOLDER
    new_config = remove_secret_placeholders(config)
    assert "api_key" not in new_config["ai"]["open_ai"]
    assert "api_key" not in new_config["ai"]["google"]
    assert "api_key" not in new_config["ai"]["anthropic"]
    assert "api_key" not in new_config["ai"]["openrouter"]
    # Ensure the original config is not modified
    assert config["ai"]["open_ai"]["api_key"] == SECRET_PLACEHOLDER
    assert config["ai"]["google"]["api_key"] == SECRET_PLACEHOLDER
    assert config["ai"]["anthropic"]["api_key"] == SECRET_PLACEHOLDER
    assert config["ai"]["openrouter"]["api_key"] == SECRET_PLACEHOLDER


def test_mask_secrets_custom_providers() -> None:
    """Test that custom_providers api_keys are masked."""
    config = PartialMarimoConfig(
        ai={
            "custom_providers": {
                "groq": {
                    "api_key": "gsk-super-secret-groq-key",
                    "base_url": "https://api.groq.com/openai/v1",
                },
                "together": {
                    "api_key": "tg-super-secret-together-key",
                    "base_url": "https://api.together.xyz/v1",
                },
                "local_provider": {
                    "base_url": "http://localhost:8000/v1",
                    # no api_key
                },
            },
        },
    )

    # Verify original values
    assert (
        config["ai"]["custom_providers"]["groq"]["api_key"]
        == "gsk-super-secret-groq-key"
    )
    assert (
        config["ai"]["custom_providers"]["together"]["api_key"]
        == "tg-super-secret-together-key"
    )

    # Mask secrets
    new_config = redact_secrets_partial(config)

    # Verify api_keys are masked
    assert (
        new_config["ai"]["custom_providers"]["groq"]["api_key"]
        == SECRET_PLACEHOLDER
    )
    assert (
        new_config["ai"]["custom_providers"]["together"]["api_key"]
        == SECRET_PLACEHOLDER
    )

    # Verify base_url is not masked
    assert (
        new_config["ai"]["custom_providers"]["groq"]["base_url"]
        == "https://api.groq.com/openai/v1"
    )
    assert (
        new_config["ai"]["custom_providers"]["together"]["base_url"]
        == "https://api.together.xyz/v1"
    )

    # Verify provider without api_key is unchanged
    assert (
        new_config["ai"]["custom_providers"]["local_provider"]["base_url"]
        == "http://localhost:8000/v1"
    )
    assert (
        "api_key" not in new_config["ai"]["custom_providers"]["local_provider"]
    )

    # Ensure the original config is not modified
    assert (
        config["ai"]["custom_providers"]["groq"]["api_key"]
        == "gsk-super-secret-groq-key"
    )
    assert (
        config["ai"]["custom_providers"]["together"]["api_key"]
        == "tg-super-secret-together-key"
    )


def test_remove_secret_placeholders_custom_providers() -> None:
    """Test that custom_providers secret placeholders are removed."""
    config = PartialMarimoConfig(
        ai={
            "custom_providers": {
                "groq": {
                    "api_key": SECRET_PLACEHOLDER,
                    "base_url": "https://api.groq.com/openai/v1",
                },
            },
        },
    )
    assert (
        config["ai"]["custom_providers"]["groq"]["api_key"]
        == SECRET_PLACEHOLDER
    )

    new_config = remove_secret_placeholders(config)

    # api_key should be removed
    assert "api_key" not in new_config["ai"]["custom_providers"]["groq"]
    # base_url should still be there
    assert (
        new_config["ai"]["custom_providers"]["groq"]["base_url"]
        == "https://api.groq.com/openai/v1"
    )

    # Ensure the original config is not modified
    assert (
        config["ai"]["custom_providers"]["groq"]["api_key"]
        == SECRET_PLACEHOLDER
    )


def test_mask_secrets_signing_private_key_path() -> None:
    """private_key_path is masked so it is never serialized to the frontend."""
    config = PartialMarimoConfig(
        signing={
            "private_key_path": "/home/user/.marimo/key.pem",
            "trusted_signers": {"SHA256:abc": "alice"},
        },
    )
    masked = redact_secrets_partial(config)
    assert masked["signing"]["private_key_path"] == SECRET_PLACEHOLDER
    # trusted_signers are public fingerprints — not masked.
    assert masked["signing"]["trusted_signers"] == {"SHA256:abc": "alice"}
    # A frontend round-trip (placeholder back to us) must not overwrite the
    # real path on save.
    assert "private_key_path" not in remove_secret_placeholders(masked).get(
        "signing", {}
    )


def test_redact_schema_sensitive_collections() -> None:
    config = MarimoConfig.from_dict(
        {
            "completion": {
                "api_key": "legacy-secret",
                "codeium_api_key": "secret",
            },
            "ai": {
                "custom_providers": {
                    "gateway": {
                        "api_key": "secret",
                        "extra_headers": {"Authorization": "Bearer secret"},
                        "base_url": "https://example.com",
                    }
                }
            },
            "mcp": {
                "mcpServers": {
                    "local": {
                        "command": "example",
                        "env": {"TOKEN": "secret"},
                    },
                    "remote": {
                        "url": "https://example.com/mcp",
                        "headers": {"Authorization": "Bearer secret"},
                        "env": {"TOKEN": "secret"},
                    },
                }
            },
        }
    )
    original = config.to_dict()
    expected = config.to_dict()
    expected["completion"]["api_key"] = SECRET_PLACEHOLDER
    del expected["completion"]["codeium_api_key"]
    gateway = expected["ai"]["custom_providers"]["gateway"]
    gateway["api_key"] = SECRET_PLACEHOLDER
    del gateway["extra_headers"]
    del expected["mcp"]["mcpServers"]["local"]["env"]
    del expected["mcp"]["mcpServers"]["remote"]["headers"]
    del expected["mcp"]["mcpServers"]["remote"]["env"]

    assert redact_secrets_partial(original) == expected
    assert redact_secrets(config).to_dict() == expected
    assert config.to_dict() == original


def test_redaction_follows_schema_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("marimo._config.secrets.MarimoConfig", _SettingsConfig)
    config = {
        "entries": [
            {"token": "secret", "label": "first"},
            {"token": "", "label": "empty"},
            {"token": None},
            {"label": "missing"},
        ],
        "providers": {"custom": {"token": "secret", "label": "provider"}},
        "unknown": {"token": "preserved"},
    }
    original = copy.deepcopy(config)
    assert redact_secrets_partial(config) == {
        "entries": [
            {"token": SECRET_PLACEHOLDER, "label": "first"},
            {"token": "", "label": "empty"},
            {"token": None},
            {"label": "missing"},
        ],
        "providers": {
            "custom": {"token": SECRET_PLACEHOLDER, "label": "provider"}
        },
        "unknown": {"token": "preserved"},
    }
    assert config == original


def test_redact_sensitive_collection_elements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "marimo._config.secrets.MarimoConfig", _ElementSettingsConfig
    )
    config = {
        "tokens": {"secret": "token", "empty": "", "null": None},
        "entries": ["token", "", None],
        "nested": [{"secret": "nested-token", "empty": ""}, {}],
    }
    original = copy.deepcopy(config)
    expected = {
        "tokens": {"secret": SECRET_PLACEHOLDER, "empty": "", "null": None},
        "entries": [SECRET_PLACEHOLDER, "", None],
        "nested": [{"secret": SECRET_PLACEHOLDER, "empty": ""}, {}],
    }

    redacted = redact_secrets_partial(config)
    assert redacted == expected
    assert _ElementSettingsConfig.from_dict(redacted).to_dict() == expected
    assert config == original


def test_removed_codeium_credentials_are_not_exposed() -> None:
    config = {
        "completion": {
            "codeium_api_key": "legacy-secret",
            "auto_close_pairs": False,
        }
    }
    assert redact_secrets_partial(config) == {
        "completion": {"auto_close_pairs": False}
    }
    assert redact_secrets(
        MarimoConfig.from_dict(config)
    ).completion.to_dict() == {
        "activate_on_typing": True,
        "signature_hint_on_typing": False,
        "copilot": False,
        "auto_close_pairs": False,
    }
    assert config == {
        "completion": {
            "codeium_api_key": "legacy-secret",
            "auto_close_pairs": False,
        }
    }


def test_unknown_provider_credentials_remain_redacted() -> None:
    config = {
        "ai": {"future_provider": {"api_key": "private-key", "model": "test"}}
    }
    assert redact_secrets_partial(config) == {
        "ai": {"future_provider": {"api_key": "********", "model": "test"}}
    }
    assert redact_secrets(MarimoConfig.from_dict(config)).to_dict()["ai"][
        "future_provider"
    ] == {"api_key": "********", "model": "test"}
    assert config["ai"]["future_provider"]["api_key"] == "private-key"


def test_mask_sensitive_collections_preserves_legacy_redaction() -> None:
    config = {
        "runtime": {"dotenv": ["/private/config.env"]},
        "mcp": {
            "mcpServers": {
                "example": {
                    "url": "https://example.invalid/mcp",
                    "headers": {"Authorization": "test-secret"},
                    "env": {"PRIVATE_KEY": "private-value"},
                }
            }
        },
    }
    original = copy.deepcopy(config)
    legacy = {
        "runtime": {},
        "mcp": {
            "mcpServers": {"example": {"url": "https://example.invalid/mcp"}}
        },
    }
    assert redact_secrets_partial(config) == legacy
    assert (
        redact_secrets(MarimoConfig.from_dict(config)).to_dict()["mcp"][
            "mcpServers"
        ]
        == legacy["mcp"]["mcpServers"]
    )
    masked = redact_secrets_partial(config, mask_collections=True)
    assert masked["runtime"]["dotenv"] == SECRET_PLACEHOLDER
    assert masked["mcp"]["mcpServers"]["example"] == {
        "url": "https://example.invalid/mcp",
        "headers": SECRET_PLACEHOLDER,
        "env": SECRET_PLACEHOLDER,
    }
    assert config == original


@pytest.mark.parametrize("tiered", [False, True])
@pytest.mark.parametrize(
    ("backend", "args"),
    [
        (
            "rest",
            {"base_url": "https://cache.invalid", "api_key": "rest-secret"},
        ),
        ("redis", {"url": "redis://user:redis-secret@cache.invalid"}),
        ("custom", {"credentials": {"token": "custom-secret"}}),
    ],
)
def test_cache_store_arguments_are_sensitive(
    backend: str, args: dict[str, Any], tiered: bool
) -> None:
    store = {"type": backend, "args": args}
    config = {"cache": {"store": [store] if tiered else store}}
    original = copy.deepcopy(config)
    visible_store = {"type": backend}
    expected = {
        "cache": {"store": [visible_store] if tiered else visible_store}
    }

    assert redact_secrets_partial(config) == expected
    typed = MarimoConfig.from_dict(config)
    typed_store = {"type": backend, "args": {}}
    assert redact_secrets(typed).to_dict()["cache"] == {
        **typed.cache.to_dict(),
        "store": [typed_store] if tiered else typed_store,
    }
    assert config == original
    assert typed.cache.to_dict()["store"] == original["cache"]["store"]
