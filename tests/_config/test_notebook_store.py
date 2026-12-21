# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
from unittest.mock import patch

import pytest

from marimo._ast.load import read_notebook
from marimo._config.manager import (
    EnvVarReader,
    MarimoConfigManager,
    ScriptConfigReader,
)
from marimo._config.notebook import read_notebook_config
from marimo._config.notebook_store import NotebookConfigStore
from marimo._config.store import MemoryConfigStore
from marimo._session.notebook import AppFileManager


@pytest.fixture(params=[".py", ".md", ".qmd"])
def notebook_path(tmp_path: Path, request: pytest.FixtureRequest) -> Path:
    path = tmp_path / ("notebook" + request.param)
    if path.suffix == ".py":
        path.write_text(
            '# /// script\n# dependencies = [] # preserve dependencies\n# [tool.other]\n# keep = true\n# ///\nimport marimo\napp = marimo.App(width="full", sql_output="auto")\n'
        )
    else:
        path.write_text(
            "---\ntitle: Example\nauthor: Author\nwidth: full\nsql_output: auto\npyproject: |\n  dependencies = [] # preserve dependencies\n  [tool.other]\n  keep = true\nmarimo-version: 0.26.1\n---\n\n```python {.marimo}\nx = 1\n```\n"
        )
    return path


@pytest.mark.parametrize("bound", [False, True])
def test_store_migrates_only_explicitly_edited_fields_and_notifies_after_commit(
    notebook_path: Path, bound: bool
) -> None:
    store = (
        AppFileManager(notebook_path).config_store
        if bound
        else NotebookConfigStore(str(notebook_path))
    )
    assert store.read() == {
        "display": {"notebook_width": "full"},
        "runtime": {"sql_output": "auto"},
    }
    events = []
    store.subscribe(
        lambda request_id, paths: events.append(
            (request_id, paths, store.read(), notebook_path.read_text())
        )
    )
    store.edit(
        lambda values: values["display"].update(notebook_width="full"),
        request_id="width",
        paths=(("display", "notebook_width"),),
    )
    source = read_notebook(str(notebook_path))
    assert source is not None
    assert "width" not in source.app.options
    assert source.app.options["sql_output"] == "auto"
    metadata = read_notebook_config(
        source.header.value, markdown=notebook_path.suffix != ".py"
    )
    assert metadata == {"display": {"notebook_width": "full"}}
    assert "preserve dependencies" in notebook_path.read_text()
    assert len(events) == 1
    assert events[0][:3] == (
        "width",
        (("display", "notebook_width"),),
        {
            "display": {"notebook_width": "full"},
            "runtime": {"sql_output": "auto"},
        },
    )
    assert events[0][3] == notebook_path.read_text()


def test_unset_removes_metadata_alias_and_legacy_fallback(
    tmp_path: Path,
) -> None:
    path = tmp_path / "notebook.py"
    path.write_text(
        '# /// script\n# [tool.marimo.display]\n# default_width = "full"\n# notebook_width = "columns"\n# ///\nimport marimo\napp = marimo.App(width="compact")\n'
    )
    store = NotebookConfigStore(str(path))
    store.edit(
        lambda values: values["display"].pop("notebook_width"),
        paths=(("display", "notebook_width"),),
    )
    assert store.read() == {}
    assert "width" not in read_notebook(str(path)).app.options
    user = MemoryConfigStore(
        {"display": {"notebook_width": "full"}}, source_id="user", label="User"
    )
    assert (
        MarimoConfigManager(user, store).get_config().display.notebook_width
        == "full"
    )


def test_failed_edits_leave_source_and_live_app_unchanged(
    notebook_path: Path,
) -> None:
    manager = AppFileManager(notebook_path)
    store = manager.config_store
    original = notebook_path.read_text()
    original_options = manager.app.config.explicit_dict()
    events = []
    store.subscribe(lambda *_: events.append(True))

    def reject(values):
        values["display"]["notebook_width"] = "compact"
        raise ValueError("Rejected")

    with pytest.raises(ValueError, match="Rejected"):
        store.edit(reject)
    with patch.object(
        manager.storage, "write", side_effect=OSError("Cannot write")
    ):
        with pytest.raises(OSError, match="Cannot write"):
            store.save_config({"display": {"notebook_width": "compact"}})
    assert notebook_path.read_text() == original
    assert manager.app.config.explicit_dict() == original_options
    assert events == []


def test_store_preserves_unrelated_invalid_values_and_latest_manifest(
    notebook_path: Path,
) -> None:
    manager = AppFileManager(notebook_path)
    store = manager.config_store
    original = notebook_path.read_text()
    notebook_path.write_text(
        original.replace("dependencies = []", 'dependencies = ["polars"]')
    )
    store.save_config({"display": {"notebook_width": "columns"}})
    assert "polars" in notebook_path.read_text()
    assert "preserve dependencies" in notebook_path.read_text()


@pytest.mark.parametrize(
    "values",
    [
        {"runtime": {"auto_instantiate": True}},
        {"ai": {"enabled": True}},
        {"server": {"host": "example.com"}},
    ],
)
def test_store_rejects_settings_excluded_from_script_metadata(
    notebook_path: Path, values: dict
) -> None:
    original = notebook_path.read_text()
    store = NotebookConfigStore(str(notebook_path))
    with pytest.raises(ValueError, match="cannot be written"):
        store.save_config(values)
    assert notebook_path.read_text() == original


def test_unnamed_store_edits_survive_first_save_and_keep_store_identity(
    tmp_path: Path,
) -> None:
    manager = AppFileManager(None)
    store = manager.config_store
    store.save_config({"display": {"notebook_width": "full"}})
    assert store.read() == {
        "display": {"notebook_width": "full"},
        "runtime": {"sql_output": "auto"},
    }
    manager.rename(tmp_path / "notebook.py")
    assert store is manager.config_store
    assert store.source == tmp_path / "notebook.py"
    assert (
        read_notebook_config((tmp_path / "notebook.py").read_text())
        == store.read()
    )


def test_notebook_store_is_registered_below_environment_overrides(
    notebook_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = AppFileManager(notebook_path).config_store
    user = MemoryConfigStore({}, source_id="user", label="User")
    monkeypatch.chdir(notebook_path.parent)
    manager = MarimoConfigManager(
        user, ScriptConfigReader(notebook_path.name), EnvVarReader()
    ).with_partial(store)
    assert not any(
        isinstance(reader, ScriptConfigReader) and reader is not store
        for reader in manager.partials
    )
    monkeypatch.setenv("MARIMO_DISPLAY_NOTEBOOK_WIDTH", "columns")
    assert manager.stores == {"user": user, "notebook": store}
    assert manager.get_config().display.notebook_width == "columns"


def test_metadata_edit_reads_latest_cells_under_writer_lock(
    tmp_path: Path,
) -> None:
    path = tmp_path / "notebook.py"
    path.write_text(
        "import marimo\napp = marimo.App()\n@app.cell\ndef _():\n    x = 1\n    return (x,)\n"
    )
    store = NotebookConfigStore(str(path))
    write = store._file_editor.writer.write_ir

    def concurrent_write(*args: Any, **kwargs: Any):
        path.write_text(path.read_text().replace("x = 1", "x = 2"))
        return write(*args, **kwargs)

    with patch.object(
        store._file_editor.writer, "write_ir", side_effect=concurrent_write
    ):
        store.save_config({"display": {"notebook_width": "full"}})
    assert "x = 2" in path.read_text()
    assert store.read() == {"display": {"notebook_width": "full"}}


def test_valid_setting_edits_preserve_unrelated_invalid_metadata(
    tmp_path: Path,
) -> None:
    path = tmp_path / "notebook.py"
    path.write_text(
        "# /// script\n# [tool.marimo.runtime]\n# sql_output = 123\n# ///\nimport marimo\napp = marimo.App()\n"
    )
    store = NotebookConfigStore(str(path))
    store.save_config({"display": {"notebook_width": "full"}})
    assert store.read() == {
        "display": {"notebook_width": "full"},
        "runtime": {"sql_output": 123},
    }


def test_file_backed_store_cache_is_invalidated_after_writes(
    notebook_path: Path,
) -> None:
    store = NotebookConfigStore(str(notebook_path))
    assert store.read()["display"]["notebook_width"] == "full"
    notebook_path.write_text(
        notebook_path.read_text().replace("full", "columns")
    )
    assert store.read()["display"]["notebook_width"] == "full"
    store._read_config.cache_clear()
    assert store.read()["display"]["notebook_width"] == "columns"
    store.save_config({"display": {"notebook_width": "compact"}})
    assert store.read()["display"]["notebook_width"] == "compact"


def test_store_cache_is_invalidated_when_switching_sources(
    tmp_path: Path,
) -> None:
    path = tmp_path / "first.py"
    path.write_text('import marimo\napp = marimo.App(width="full")\n')
    other = tmp_path / "second.py"
    other.write_text('import marimo\napp = marimo.App(width="columns")\n')
    store = NotebookConfigStore(str(path))
    assert store.read()["display"]["notebook_width"] == "full"
    store.filename = str(other)
    assert store.read()["display"]["notebook_width"] == "columns"
    manager = AppFileManager(other)
    store.bind(manager)
    manager.app.update_config({"width": "compact"})
    assert store.read()["display"]["notebook_width"] == "compact"
    store.bind(None)
    assert store.read()["display"]["notebook_width"] == "columns"


@pytest.mark.parametrize("metadata", [False, True])
def test_file_watch_publishes_reloaded_notebook_settings(
    tmp_path: Path, metadata: bool
) -> None:
    path = tmp_path / "notebook.py"
    path.write_text('import marimo\napp = marimo.App(width="compact")\n')
    manager = AppFileManager(path)
    notifications = []
    manager.config_store.subscribe(
        lambda _request, _paths: notifications.append(
            manager.config_store.read()
        )
    )
    path.write_text(
        '# /// marimo\n# [display]\n# notebook_width = "full"\n# ///\n'
        "import marimo\napp = marimo.App()\n"
        if metadata
        else 'import marimo\napp = marimo.App(width="full")\n'
    )
    manager.reload()
    assert notifications == [{"display": {"notebook_width": "full"}}]


def test_store_uses_metadata_editor_without_a_file_manager() -> None:
    import copy

    from marimo._config.notebook_store import NotebookMetadata

    class Editor:
        path: str | None = None

        def __init__(self) -> None:
            self.metadata = NotebookMetadata(
                "# Keep this comment\n",
                {"width": "full", "app_title": "Title"},
            )

        def read_metadata(self) -> NotebookMetadata:
            return copy.deepcopy(self.metadata)

        def edit_metadata(
            self, transform: Callable[[NotebookMetadata], NotebookMetadata]
        ) -> str:
            self.metadata = transform(self.read_metadata())
            return "saved metadata"

    editor = Editor()
    store = NotebookConfigStore(None, editor=editor)
    assert store.read() == {"display": {"notebook_width": "full"}}
    store.save_config({"display": {"notebook_width": "columns"}})
    assert editor.metadata.options == {"app_title": "Title"}
    assert "# Keep this comment" in editor.metadata.header
    assert store.last_content == "saved metadata"
    assert store.read() == {"display": {"notebook_width": "columns"}}
    store.bind(None)
    assert store.read() == {"display": {"notebook_width": "columns"}}
