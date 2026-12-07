# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from marimo._config.manager import UserConfigStore
from marimo._config.store import ConfigStore, MemoryConfigStore

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize("memory", [False, True], ids=["toml", "memory"])
def test_store_edits_are_atomic_and_notify_after_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, memory: bool
) -> None:
    store: ConfigStore
    if memory:
        store = MemoryConfigStore({}, source_id="test", label="Test")
    else:
        store = UserConfigStore()
        path = tmp_path / "config.toml"
        path.write_text("")
        monkeypatch.setattr(store, "get_config_path", lambda: str(path))
    events = []
    unsubscribe = store.subscribe(
        lambda request_id, paths: events.append(
            (request_id, paths, store.read())
        )
    )
    store.edit(
        lambda values: values.update(display={"theme": "dark"}),
        request_id="edit",
        paths=(("display", "theme"),),
    )
    assert events == [
        ("edit", (("display", "theme"),), {"display": {"theme": "dark"}})
    ]

    def fail(values):
        values["display"]["theme"] = "light"
        raise ValueError("Reject this edit")

    with pytest.raises(ValueError, match="Reject this edit"):
        store.edit(fail, request_id="rejected")
    assert store.read() == {"display": {"theme": "dark"}}
    assert len(events) == 1
    unsubscribe()
    store.edit(lambda values: values.clear(), request_id="clear")
    assert store.read() == {}
    assert len(events) == 1


def test_store_ids_are_unique_within_a_configuration_manager() -> None:
    from marimo._config.manager import MarimoConfigManager

    manager = MarimoConfigManager(
        MemoryConfigStore({}, source_id="same", label="First"),
        MemoryConfigStore({}, source_id="same", label="Second"),
    )
    with pytest.raises(
        ValueError, match="Duplicate configuration source ID: same"
    ):
        _ = manager.stores


@pytest.mark.parametrize("write", ["edit", "save"])
def test_missing_user_config_is_created_only_when_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, write: str
) -> None:
    path = tmp_path / "missing" / "marimo.toml"
    monkeypatch.setattr(
        "marimo._config.manager.get_user_config_path", lambda: None
    )
    monkeypatch.setattr("marimo._utils.xdg.marimo_config_path", lambda: path)
    store = UserConfigStore()
    assert store.get_config_path() == str(path)
    assert store.source == path
    assert store.read() == {}
    assert not path.parent.exists()

    if write == "edit":

        def reject(_values):
            raise ValueError("Reject this edit")

        with pytest.raises(ValueError, match="Reject this edit"):
            store.edit(reject)
        assert not path.parent.exists()
        store.edit(lambda values: values.update(display={"theme": "dark"}))
    else:
        store.save_config({"display": {"theme": "dark"}})
    assert path.is_file()
    assert store.read()["display"]["theme"] == "dark"
