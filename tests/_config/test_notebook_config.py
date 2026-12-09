# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

import pytest

from marimo._ast.load import read_notebook
from marimo._config.config import merge_default_config
from marimo._config.manager import (
    EnvVarReader,
    MarimoConfigManager,
    ScriptConfigReader,
)
from marimo._config.notebook import creation_config, update_config_header
from marimo._config.store import MemoryConfigStore
from marimo._environments import script_metadata
from marimo._session.notebook import AppFileManager


def manager(path: Path, values: dict) -> MarimoConfigManager:
    return MarimoConfigManager(
        MemoryConfigStore(values, source_id="user", label="User"),
        ScriptConfigReader(str(path)),
    )


def test_only_sql_output_is_persisted_on_creation() -> None:
    assert creation_config(
        merge_default_config(
            {
                "display": {
                    "notebook_width": "full",
                    "custom_css": ["theme.css"],
                },
                "runtime": {"sql_output": "native", "auto_download": ["html"]},
            }
        )
    ) == {"runtime": {"sql_output": "native"}}


@pytest.mark.parametrize("suffix", [".py", ".md", ".qmd"])
@pytest.mark.parametrize("sql_output", ["auto", "native"])
def test_new_notebook_preserves_sql_when_shared(
    tmp_path: Path, suffix: str, sql_output: str
) -> None:
    path = tmp_path / ("notebook" + suffix)
    notebook = AppFileManager(
        None,
        config_manager=MarimoConfigManager(
            MemoryConfigStore(
                (
                    merge_default_config(
                        {"runtime": {"sql_output": sql_output}}
                    )
                ).to_dict(),
                source_id="user",
                label="User",
            )
        ),
    )
    notebook.rename(path)
    source = read_notebook(str(path))
    assert source is not None
    assert {
        key: value
        for key, value in source.app.options.items()
        if key != "app_title"
    } == {}
    assert ScriptConfigReader(str(path)).read() == {
        "runtime": {"sql_output": sql_output}
    }
    receiver = manager(
        path,
        {
            "display": {"notebook_width": "full"},
            "runtime": {"sql_output": "pandas", "auto_download": ["html"]},
        },
    ).get_config()
    assert (
        receiver.runtime.sql_output,
        receiver.display.notebook_width,
        receiver.runtime.auto_download,
    ) == (sql_output, "full", ["html"])


def test_legacy_arguments_and_metadata_are_resolved_per_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "notebook.py"
    path.write_text(
        script_metadata.dumps(
            {
                "tool": {
                    "marimo": {
                        "display": {"notebook_width": "full", "custom_css": []}
                    }
                }
            }
        )
        + '\nimport marimo\napp = marimo.App(width="compact", sql_output="auto", css_file="old.css")\n'
    )
    config_manager = manager(
        path,
        {
            "runtime": {"sql_output": "pandas"},
            "display": {
                "notebook_width": "columns",
                "custom_css": ["inherited.css"],
            },
        },
    )
    config = config_manager.get_config()
    assert (
        config.display.notebook_width,
        config.display.custom_css,
        config.runtime.sql_output,
    ) == ("full", [], "auto")
    origins = config_manager.get_config_with_sources().origins
    assert origins[("runtime", "sql_output")] == path
    monkeypatch.setenv("MARIMO_RUNTIME_SQL_OUTPUT", "native")
    assert (
        config_manager.with_partial(EnvVarReader())
        .get_config()
        .runtime.sql_output
        == "native"
    )


@pytest.mark.parametrize(
    ("legacy", "canonical"),
    [
        ("default_width", "notebook_width"),
        ("default_sql_output", "sql_output"),
        ("default_auto_download", "auto_download"),
    ],
)
def test_deprecated_aliases_normalize_before_layer_resolution(
    tmp_path: Path, legacy: str, canonical: str
) -> None:
    section, lower, higher = (
        ("display", "full", "compact")
        if canonical == "notebook_width"
        else ("runtime", "native", "auto")
        if canonical == "sql_output"
        else ("runtime", ["html"], [])
    )
    path = tmp_path / "notebook.py"
    path.write_text(
        script_metadata.dumps(
            {"tool": {"marimo": {section: {legacy: higher}}}}
        )
        + "\nimport marimo\napp = marimo.App()\n"
    )
    config_manager = manager(path, {section: {canonical: lower}})
    assert config_manager.get_config().to_dict()[section][canonical] == higher
    assert (
        config_manager.get_config_with_sources().origins[(section, canonical)]
        == path
    )
    assert legacy not in config_manager.get_config().to_dict()[section]
    assert (
        merge_default_config(
            {section: {legacy: higher, canonical: lower}}
        ).to_dict()[section][canonical]
        == lower
    )


@pytest.mark.parametrize("suffix", [".py", ".md", ".qmd"])
def test_editing_migrates_only_the_edited_setting(
    tmp_path: Path, suffix: str
) -> None:
    path = tmp_path / ("notebook" + suffix)
    if suffix == ".py":
        path.write_text(
            'import marimo\napp = marimo.App(width="full", sql_output="auto", auto_download=["html"], css_file="old.css", html_head_file="head.html")\n'
        )
    else:
        path.write_text(
            "---\nwidth: full\nsql_output: auto\nauto_download: [html]\ncss_file: old.css\nhtml_head_file: head.html\n---\n"
        )
    notebook = AppFileManager(path)
    notebook.config_reader = manager(path, {})
    notebook.save_app_config({"width": "compact"})
    notebook.save_app_config({"app_title": "A title"})
    source = read_notebook(str(path))
    assert source is not None
    assert source.app.options == {
        "app_title": "A title",
        "sql_output": "auto",
        "auto_download": ["html"],
        "css_file": "old.css",
        "html_head_file": "head.html",
    }
    assert (
        ScriptConfigReader(str(path)).read()["display"]["notebook_width"]
        == "compact"
    )
    assert notebook.notebook_config().display.notebook_width == "compact"


def test_ordinary_save_does_not_migrate_legacy_arguments(
    tmp_path: Path,
) -> None:
    path = tmp_path / "notebook.py"
    path.write_text(
        'import marimo\napp = marimo.App(width="compact", sql_output="auto", auto_download=[])\n'
    )
    notebook = AppFileManager(path)
    notebook.save_app_config({})
    source = read_notebook(str(path))
    assert source is not None
    assert source.app.options == {
        "width": "compact",
        "sql_output": "auto",
        "auto_download": [],
    }
    assert script_metadata.loads(path.read_text()) is None


def test_edit_preserves_latest_header_and_unknown_metadata(
    tmp_path: Path,
) -> None:
    path = tmp_path / "notebook.py"
    path.write_text(
        "# original comment\n"
        + script_metadata.dumps(
            {"dependencies": ["marimo"], "tool": {"other": {"enabled": True}}}
        )
        + "\nimport marimo\napp = marimo.App()\n"
    )
    notebook = AppFileManager(path)
    path.write_text(
        path.read_text().replace('["marimo"]', '["marimo", "polars"]')
    )
    notebook.save_app_config({"sql_output": "native"})
    metadata = script_metadata.loads(path.read_text())
    assert metadata == {
        "dependencies": ["marimo", "polars"],
        "tool": {
            "other": {"enabled": True},
            "marimo": {"runtime": {"sql_output": "native"}},
        },
    }
    assert "# original comment" in path.read_text()


def test_header_edit_preserves_toml_comments() -> None:
    header = '# /// script\n# dependencies = [] # dependencies comment\n# [tool.marimo.display]\n# notebook_width = "full" # width comment\n# ///'
    edited = update_config_header(
        header, {"display": {"notebook_width": "compact"}}
    )
    assert "# dependencies = [] # dependencies comment" in edited
    assert '# notebook_width = "compact" # width comment' in edited


def test_runtime_reads_resolved_sql_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from marimo._ast.app_config import _AppConfig
    from marimo._sql import utils

    path = tmp_path / "notebook.py"
    path.write_text("import marimo\napp = marimo.App(sql_output='auto')\n")
    context = SimpleNamespace(
        filename=str(path),
        app_config=_AppConfig.from_untrusted_dict({"sql_output": "auto"}),
        marimo_config=merge_default_config(
            {"runtime": {"sql_output": "native"}}
        ),
    )
    monkeypatch.setattr(utils, "runtime_context_installed", lambda: True)
    monkeypatch.setattr(utils, "get_context", lambda: context)
    assert utils.get_configured_sql_output_format() == "native"
    context.filename = None
    assert utils.get_configured_sql_output_format() == "native"


def test_cell_saves_publish_effective_width_after_migration(
    tmp_path: Path,
) -> None:
    path = tmp_path / "notebook.py"
    path.write_text("import marimo\napp = marimo.App()\n")
    notebook = AppFileManager(path)
    notebook.save_app_config({"width": "full"})
    published = []
    notebook.on_persisted = lambda _cells, config: published.append(config)
    notebook.save_from_cells([])
    assert published[-1] == {}
    assert notebook.notebook_config().display.notebook_width == "full"


def test_in_memory_app_arguments_respect_metadata_and_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "notebook.py"
    path.write_text(
        '# /// script\n# [tool.marimo.runtime]\n# sql_output = "native"\n# ///\nimport marimo\napp = marimo.App(sql_output="auto")\n'
    )
    config = manager(path, {}).with_partial(
        ScriptConfigReader(str(path), app_options={"sql_output": "pandas"})
    )
    assert config.get_config().runtime.sql_output == "native"
    monkeypatch.setenv("MARIMO_RUNTIME_SQL_OUTPUT", "polars")
    assert (
        config.with_partial(EnvVarReader()).get_config().runtime.sql_output
        == "polars"
    )
    assert ScriptConfigReader(
        None, app_options={"sql_output": "native"}
    ).read() == {"runtime": {"sql_output": "native"}}


def test_creation_uses_resolved_flagged_fields(
    tmp_path: Path,
) -> None:
    from marimo._config.config_schema import (
        DisplayConfig,
        MarimoConfig,
        RuntimeConfig,
    )

    config = MarimoConfig(
        display=DisplayConfig(notebook_width="full"),
        runtime=RuntimeConfig(sql_output="native", auto_download=["html"]),
    )
    defaults = manager(tmp_path / "new.py", config.to_dict())
    notebook = AppFileManager(None, config_manager=defaults)
    assert script_metadata.loads(notebook.to_code())["tool"]["marimo"] == {
        "runtime": {"sql_output": "native"}
    }


def test_first_save_of_an_empty_file_publishes_creation_metadata(
    tmp_path: Path,
) -> None:
    path = tmp_path / "notebook.py"
    path.touch()
    notebook = AppFileManager(path)
    assert notebook.notebook_config().runtime.sql_output == "auto"
    notebook.save_from_cells([])
    assert notebook.notebook_config().runtime.sql_output == "auto"


def test_invalid_notebook_css_does_not_break_host_config(
    tmp_path: Path,
) -> None:
    path = tmp_path / "notebook.py"
    path.write_text(
        '# /// script\n# [tool.marimo.display]\n# custom_css = "invalid"\n# notebook_width = "full"\n# ///\nimport marimo\napp = marimo.App()\n'
    )
    assert (
        AppFileManager(path).notebook_config().display.notebook_width == "full"
    )


def test_metadata_only_file_retains_settings_when_opened_and_saved(
    tmp_path: Path,
) -> None:
    path = tmp_path / "new.py"
    path.write_text(
        '# /// script\n# [tool.marimo.formatting]\n# line_length = 123\n# [tool.marimo.runtime]\n# sql_output = "native"\n# ///\n'
    )
    notebook = AppFileManager(path)
    assert notebook.config_store.read() == {
        "formatting": {"line_length": 123},
        "runtime": {"sql_output": "native"},
    }
    notebook.save_from_cells([])
    assert ScriptConfigReader(str(path)).read() == notebook.config_store.read()
