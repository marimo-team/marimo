# Copyright 2026 Marimo. All rights reserved.

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from marimo._config.config_schema import StoreConfig
from marimo._config.manager import MarimoConfigManager
from marimo._config.store import MemoryConfigStore
from marimo._save.stores import (
    DEFAULT_STORE,
    FileStore,
    RestStore,
    Store,
    TieredStore,
    _get_store_from_config,
    configured_cache_store,
    get_store,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


class TestGetStoreFromConfig:
    def test_none_config(self) -> None:
        """Test that None config returns the default store."""
        store = _get_store_from_config(None)
        assert isinstance(store, DEFAULT_STORE)

    def test_empty_list_config(self) -> None:
        """Test that an empty list config returns the default store."""
        store = _get_store_from_config([])
        assert isinstance(store, DEFAULT_STORE)

    def test_list_with_none_config(self) -> None:
        """Test that a list with None items returns the default store."""
        store = _get_store_from_config([None])
        assert isinstance(store, DEFAULT_STORE)

    def test_single_item_list(self) -> None:
        """Test that a list with a single valid item returns that item's store."""
        config = [{"type": "file", "args": {"save_path": "/tmp/test"}}]
        store = _get_store_from_config(
            [StoreConfig.from_dict(item) for item in config]
        )
        assert isinstance(store, FileStore)
        assert store.save_path.as_posix() == "/tmp/test"

    def test_multi_item_list(self) -> None:
        """Test that a list with multiple items returns a TieredStore."""
        config = [
            {"type": "file", "args": {"save_path": "/tmp/test1"}},
            {"type": "file", "args": {"save_path": "/tmp/test2"}},
        ]
        store = _get_store_from_config(
            [StoreConfig.from_dict(item) for item in config]
        )
        assert isinstance(store, TieredStore)
        assert len(store.stores) == 2
        assert all(isinstance(s, FileStore) for s in store.stores)
        assert store.stores[0].save_path.as_posix() == "/tmp/test1"
        assert store.stores[1].save_path.as_posix() == "/tmp/test2"

    def test_dict_config(self) -> None:
        """Test that a dict config returns the appropriate store."""
        config = {"type": "file", "args": {"save_path": "/tmp/test"}}
        store = _get_store_from_config(StoreConfig.from_dict(config))
        assert isinstance(store, FileStore)
        assert store.save_path.as_posix() == "/tmp/test"

    def test_invalid_store_type(self) -> None:
        """Test that an invalid store type returns the default store."""
        config = StoreConfig(type="invalid")
        store = _get_store_from_config(config)
        assert isinstance(store, DEFAULT_STORE)

    def test_store_creation_error(self) -> None:
        """Test that an error during store creation returns the default store."""
        config = {"type": "file", "args": {"invalid_arg": "value"}}
        store = _get_store_from_config(StoreConfig.from_dict(config))
        assert isinstance(store, DEFAULT_STORE)

    def test_missing_store_type_uses_default(self) -> None:
        """Test that a missing store type uses the default store type."""
        config = {"args": {}}
        store = _get_store_from_config(StoreConfig.from_dict(config))
        assert isinstance(store, DEFAULT_STORE)


class TestGetStore:
    """get_store reads the store from top-level `[cache].store`."""

    def _store_for(self, monkeypatch, config) -> object:
        from marimo._save import stores as stores_mod

        manager = MarimoConfigManager(
            MemoryConfigStore(config, source_id="user", label="User")
        )

        monkeypatch.setattr(
            "marimo._config.manager.get_default_config_manager",
            lambda **_kwargs: manager,
        )
        return stores_mod.get_store()

    def test_top_level_cache_store(self, monkeypatch) -> None:
        store = self._store_for(
            monkeypatch,
            {
                "cache": {
                    "store": {"type": "file", "args": {"save_path": "/tmp/a"}}
                }
            },
        )
        assert isinstance(store, FileStore)
        assert store.save_path.as_posix() == "/tmp/a"

    def test_no_cache_config_uses_default(self, monkeypatch) -> None:
        store = self._store_for(monkeypatch, {})
        assert isinstance(store, DEFAULT_STORE)


class TestConfiguredCacheStore:
    """configured_cache_store tells an explicit store apart from the default."""

    def _store_for(self, monkeypatch, config) -> object:
        from marimo._save import stores as stores_mod

        manager = MarimoConfigManager(
            MemoryConfigStore(config, source_id="user", label="User")
        )

        monkeypatch.setattr(
            "marimo._config.manager.get_default_config_manager",
            lambda **_kwargs: manager,
        )
        return stores_mod.configured_cache_store()

    def test_a_configured_store_is_returned(self, monkeypatch) -> None:
        store = self._store_for(
            monkeypatch,
            {
                "cache": {
                    "store": {"type": "file", "args": {"save_path": "/tmp/a"}}
                }
            },
        )
        assert isinstance(store, FileStore)
        assert store.save_path.as_posix() == "/tmp/a"

    def test_an_unset_store_is_none(self, monkeypatch) -> None:
        assert self._store_for(monkeypatch, {}) is None
        assert (
            self._store_for(monkeypatch, {"cache": {"verification": "on"}})
            is None
        )


class TestCacheStoreProvenance:
    """cache_store_is_untrusted flags a store set by a project/script layer."""

    def _untrusted_for(self, monkeypatch, overrides) -> bool:
        from marimo._save import stores as stores_mod

        class _Mgr:
            def get_config_overrides(self):
                # project + script + env, merged (env never sets a store).
                return overrides

        monkeypatch.setattr(
            "marimo._config.manager.get_default_config_manager",
            lambda **_kwargs: _Mgr(),
        )
        return stores_mod.cache_store_is_untrusted()

    def test_project_store_is_untrusted(self, monkeypatch) -> None:
        assert self._untrusted_for(
            monkeypatch, {"cache": {"store": {"type": "rest"}}}
        )

    def test_script_store_is_untrusted(self, monkeypatch) -> None:
        assert self._untrusted_for(
            monkeypatch, {"cache": {"store": [{"type": "file"}]}}
        )

    def test_no_override_store_is_trusted(self, monkeypatch) -> None:
        # Store set only in the (trusted) user layer never appears in overrides.
        assert not self._untrusted_for(monkeypatch, {})
        assert not self._untrusted_for(
            monkeypatch, {"cache": {"verification": "on"}}
        )


@pytest.mark.parametrize("factory", [get_store, configured_cache_store])
@pytest.mark.parametrize("tiered", [False, True])
def test_store_construction_preserves_sensitive_arguments(
    factory: Callable[[], Store | None],
    tiered: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rest_args = {
        "base_url": "https://cache.invalid",
        "api_key": "cache-secret",
        "project_id": "project",
    }
    rest_config = {"type": "rest", "args": rest_args}
    store_config = (
        [
            {"type": "file", "args": {"save_path": str(tmp_path)}},
            rest_config,
        ]
        if tiered
        else rest_config
    )
    manager = MarimoConfigManager(
        MemoryConfigStore(
            {"cache": {"store": store_config}},
            source_id="user",
            label="User",
        )
    )
    monkeypatch.setattr(
        "marimo._config.manager.get_default_config_manager",
        lambda **_kwargs: manager,
    )

    store = factory()
    if tiered:
        assert isinstance(store, TieredStore)
        local, store = store.stores
        assert isinstance(local, FileStore)
        assert local.save_path == tmp_path
    assert isinstance(store, RestStore)
    assert {
        "base_url": store.base_url,
        "api_key": store.api_key,
        "project_id": store.project_id,
    } == rest_args
    visible = (
        [{"type": "file", "args": {}}, {"type": "rest", "args": {}}]
        if tiered
        else {"type": "rest", "args": {}}
    )
    assert manager.get_config().cache.to_dict()["store"] == visible
