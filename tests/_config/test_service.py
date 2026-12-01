# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import msgspec
import pytest
from inline_snapshot import snapshot

from marimo._config.manager import (
    MarimoConfigManager,
    OverrideConfigReader,
    UserConfigStore,
)
from marimo._config.models import (
    ConfigurationChange,
    ConfigurationProvenance,
    UpdateConfigurationRequest,
)
from marimo._config.service import (
    ConfigurationException,
    ConfigurationService,
    MemoryUserConfigStore,
    decode_configuration_update,
)


@pytest.fixture
def service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> ConfigurationService:
    store = UserConfigStore(create_if_missing=False)
    monkeypatch.setattr(
        store, "get_config_path", lambda: str(tmp_path / "marimo.toml")
    )
    return ConfigurationService(MarimoConfigManager(store))


def update(service: ConfigurationService, *changes: ConfigurationChange):
    return service.update(
        UpdateConfigurationRequest(source_id="user", changes=list(changes))
    )


def test_selected_source_and_effective_provenance(
    service: ConfigurationService,
) -> None:
    update(
        service, ConfigurationChange(path=("display", "theme"), value="dark")
    )
    manager = service.manager.with_overrides({"display": {"theme": "light"}})
    result = ConfigurationService(manager).read()
    assert {
        "source": result.source_config,
        "effective": result.effective_config.display.theme,
        "provenance": [
            item
            for item in result.provenance
            if item.path == ("display", "theme")
        ],
    } == snapshot(
        {
            "source": {"display": {"theme": "dark"}},
            "effective": "light",
            "provenance": [
                ConfigurationProvenance(
                    path=("display", "theme"), source_id="source-0"
                )
            ],
        }
    )
    selected = ConfigurationService(manager).read("source-0")
    assert selected.source_config == {"display": {"theme": "light"}}


@pytest.mark.parametrize("memory", [False, True])
def test_unset_inherits_and_preserves_other_fields(
    service: ConfigurationService, memory: bool
) -> None:
    if memory:
        service = ConfigurationService(
            MarimoConfigManager(MemoryUserConfigStore({}))
        )
    update(
        service,
        ConfigurationChange(path=("display", "theme"), value="dark"),
        ConfigurationChange(path=("save", "autosave_delay"), value=2000),
    )
    result = update(
        service, ConfigurationChange(path=("display", "theme"), unset=True)
    )
    assert result.source_config == snapshot(
        {"display": {}, "save": {"autosave_delay": 2000}}
    )
    assert result.effective_config.display.theme == "light"
    assert (
        next(
            item.source_id
            for item in result.provenance
            if item.path == ("display", "theme")
        )
        == "default"
    )


@pytest.mark.parametrize(
    "changes",
    [
        [
            ConfigurationChange(
                path=("display", "theme"), value="secret-invalid-enum"
            )
        ],
        [
            ConfigurationChange(path=("display", "theme"), value="dark"),
            ConfigurationChange(path=("server", "port"), value=100000),
        ],
        [ConfigurationChange(path=("display", "theme"))],
        [
            ConfigurationChange(
                path=("display", "theme"), value="dark", unset=True
            )
        ],
        [
            ConfigurationChange(path=("display", "theme"), value="dark"),
            ConfigurationChange(path=("display", "theme"), unset=True),
        ],
        [ConfigurationChange(path=("unknown",), value=True)],
    ],
)
def test_invalid_updates_do_not_write(
    service: ConfigurationService, changes: list[ConfigurationChange]
) -> None:
    path = Path(service.manager.user_config_mgr.get_config_path())
    path.write_text('# keep\n[display]\ntheme = "light"\n')
    original = path.read_bytes()
    with pytest.raises(ConfigurationException) as error:
        update(service, *changes)
    assert error.value.error.code == "validation_error"
    assert (
        "secret-invalid-enum"
        not in msgspec.json.encode(error.value.error).decode()
    )
    assert path.read_bytes() == original


def test_preserve_comments_unknown_and_unrelated_invalid_fields(
    service: ConfigurationService,
) -> None:
    path = Path(service.manager.user_config_mgr.get_config_path())
    path.write_text(
        '# heading\n[display]\n# theme\ntheme = "light"\nfuture = 3\n[completion]\ncopilot = "invalid"\n'
    )
    result = update(
        service, ConfigurationChange(path=("display", "theme"), value="dark")
    )
    assert "# heading" in path.read_text()
    assert "# theme" in path.read_text()
    assert result.source_config == snapshot(
        {
            "display": {"theme": "dark", "future": 3},
            "completion": {"copilot": "invalid"},
        }
    )
    assert result.effective_config.completion.copilot is False
    assert (
        next(
            item.source_id
            for item in result.provenance
            if item.path == ("completion", "copilot")
        )
        == "default"
    )


def test_collections_replace_and_secrets_are_masked(
    service: ConfigurationService,
) -> None:
    update(
        service,
        ConfigurationChange(
            path=("ai", "open_ai", "api_key"), value="secret-key"
        ),
        ConfigurationChange(
            path=("keymap", "overrides"), value={"a": "b", "c": "d"}
        ),
    )
    result = update(
        service,
        ConfigurationChange(path=("keymap", "overrides"), value={"a": "z"}),
    )
    assert result.source_config == snapshot(
        {
            "ai": {"open_ai": {"api_key": "********"}},
            "keymap": {"overrides": {"a": "z"}},
        }
    )
    assert result.effective_config.ai.open_ai.api_key == "********"
    assert (
        service.manager.get_config(hide_secrets=False).ai.open_ai.api_key
        == "secret-key"
    )


def test_toml_null_is_not_unset(service: ConfigurationService) -> None:
    with pytest.raises(ConfigurationException) as error:
        update(
            service, ConfigurationChange(path=("ai", "max_tokens"), value=None)
        )
    assert error.value.error.code == "unsupported_value"
    memory = ConfigurationService(
        MarimoConfigManager(MemoryUserConfigStore({}))
    )
    assert update(
        memory, ConfigurationChange(path=("ai", "max_tokens"), value=None)
    ).source_config == {"ai": {"max_tokens": None}}


def test_masked_collection_edit_retains_secret(
    service: ConfigurationService,
) -> None:
    update(
        service,
        ConfigurationChange(
            path=("ai", "custom_providers"),
            value={
                "custom": {
                    "api_key": "secret",
                    "base_url": "https://example.com",
                }
            },
        ),
    )
    result = update(
        service,
        ConfigurationChange(
            path=("ai", "custom_providers"),
            value={
                "custom": {
                    "api_key": "********",
                    "base_url": "https://example.org",
                }
            },
        ),
    )
    assert result.source_config == {
        "ai": {
            "custom_providers": {
                "custom": {
                    "api_key": "********",
                    "base_url": "https://example.org",
                }
            }
        }
    }
    assert (
        service.manager.get_config(hide_secrets=False).to_dict()["ai"][
            "custom_providers"
        ]["custom"]["api_key"]
        == "secret"
    )


def test_recovery_provenance() -> None:
    service = ConfigurationService(
        MarimoConfigManager(
            MemoryUserConfigStore({"cache": {"verification": "invalid"}})
        )
    )
    result = service.read()
    assert result.effective_config.cache.verification == "on"
    assert (
        next(
            item.source_id
            for item in result.provenance
            if item.path == ("cache", "verification")
        )
        == "recovery"
    )
    assert service.read("recovery").source_config == {
        "cache": {"verification": "on"}
    }


def test_failure_does_not_truncate_file(service: ConfigurationService) -> None:
    path = Path(service.manager.user_config_mgr.get_config_path())
    path.write_text('[display]\ntheme = "light"\n')
    original = path.read_bytes()
    with patch("marimo._config.manager.os.replace", side_effect=OSError):
        with pytest.raises(ConfigurationException) as error:
            update(
                service,
                ConfigurationChange(path=("display", "theme"), value="dark"),
            )
    assert error.value.error.code == "persistence_error"
    assert path.read_bytes() == original
    assert list(path.parent.iterdir()) == [path]


def test_read_only_sources(service: ConfigurationService) -> None:
    for source in ("default",):
        with pytest.raises(ConfigurationException) as error:
            service.update(
                UpdateConfigurationRequest(source_id=source, changes=[])
            )
        assert error.value.error.code == "read_only_source"
    with pytest.raises(ConfigurationException) as error:
        ConfigurationService(service.manager, writable=False).update(
            UpdateConfigurationRequest(source_id="user", changes=[])
        )
    assert error.value.error.code == "read_only_source"


def test_grouped_resolution_matches_manager() -> None:
    manager = MarimoConfigManager(
        MemoryUserConfigStore(
            {
                "ai": {
                    "custom_providers": {
                        "a": {"api_key": "secret"},
                        "b": {"base_url": "https://example.com"},
                    }
                }
            }
        ),
        OverrideConfigReader(
            {
                "ai": {
                    "custom_providers": {
                        "a": {"base_url": "https://example.org"}
                    }
                }
            }
        ),
        OverrideConfigReader(
            {"ai": {"custom_providers": {"a": {"project": "p"}}}}
        ),
    )
    assert (
        ConfigurationService(manager).read().effective_config
        == manager.get_config()
    )


@pytest.mark.parametrize(
    "payload",
    [
        b"{",
        b"{}",
        b'{"sourceId": "user", "changes": [{"path": [1], "value": 1}]}',
    ],
)
def test_decode_invalid_request(payload: bytes) -> None:
    with pytest.raises(ConfigurationException) as error:
        decode_configuration_update(payload)
    assert error.value.error.code == "invalid_request"
