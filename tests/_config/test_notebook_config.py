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
from marimo._config.notebook import (
    creation_config,
    read_notebook_config,
    update_config_header,
)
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
    if suffix == ".py":
        assert script_metadata.loads(path.read_text()) is None
    else:
        from marimo._convert.markdown.to_ir import extract_frontmatter

        frontmatter, _ = extract_frontmatter(path.read_text())
        assert "pyproject" not in frontmatter
        assert script_metadata.loads(frontmatter["header"]) is None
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
        "tool": {"other": {"enabled": True}},
    }
    assert read_notebook_config(path.read_text()) == {
        "runtime": {"sql_output": "native"}
    }
    assert "# original comment" in path.read_text()


def test_header_edit_preserves_toml_comments() -> None:
    header = '# /// script\n# dependencies = [] # dependencies comment\n# [tool.marimo.display]\n# notebook_width = "full" # width comment\n# ///'
    edited = update_config_header(
        header, {"display": {"notebook_width": "compact"}}
    )
    assert "# dependencies = [] # dependencies comment" in edited
    assert '# notebook_width = "compact"' in edited
    assert "[tool.marimo.display]" not in edited
    assert read_notebook_config(edited) == {
        "display": {"notebook_width": "compact"}
    }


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
    assert script_metadata.loads(notebook.to_code()) is None
    assert script_metadata.loads(notebook.to_code(), block_type="marimo") == {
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


def test_owned_block_overrides_legacy_metadata_per_setting() -> None:
    legacy = script_metadata.dumps(
        {
            "tool": {
                "marimo": {
                    "display": {
                        "default_width": "full",
                        "custom_css": ["legacy.css"],
                    },
                    "runtime": {"sql_output": "native"},
                }
            }
        }
    )
    owned = script_metadata.wrap_block(
        '[display]\nnotebook_width = "compact"\ncustom_css = []',
        block_type="marimo",
    )
    assert read_notebook_config(legacy + "\n" + owned) == {
        "display": {"notebook_width": "compact", "custom_css": []},
        "runtime": {"sql_output": "native"},
    }


def test_owned_metadata_uses_the_same_restrictions_as_legacy_metadata() -> (
    None
):
    header = script_metadata.wrap_block(
        '[runtime]\nsql_output = "native"\nauto_instantiate = true\n'
        '[ai]\nenabled = true\n[server]\nhost = "example.com"',
        block_type="marimo",
    )
    assert read_notebook_config(header) == {
        "runtime": {"sql_output": "native"}
    }


def test_edits_preserve_dependency_manifest_without_adding_settings_to_it() -> (
    None
):
    manifest = '# /// script\n# dependencies = ["marimo"] # keep this\n# [tool.uv]\n# exclude-newer = "2026-01-01"\n# ///'
    header = "#!/usr/bin/env python\n" + manifest + "\n# user comment\n"
    updated = update_config_header(
        header, {"display": {"notebook_width": "full"}}
    )
    assert updated.startswith("#!/usr/bin/env python\n# /// marimo\n")
    assert manifest in updated
    assert "[tool.marimo" not in updated
    assert "# user comment" in updated
    assert read_notebook_config(updated) == {
        "display": {"notebook_width": "full"}
    }
    assert (
        update_config_header(updated, {"display": {"notebook_width": "full"}})
        == updated
    )


def test_owned_edits_preserve_comments_and_unknown_values() -> None:
    header = '# /// marimo\n# [display]\n# notebook_width = "full" # keep comment\n# [future]\n# enabled = true\n# ///'
    updated = update_config_header(
        header, {"display": {"notebook_width": "compact"}}
    )
    assert '# notebook_width = "compact" # keep comment' in updated
    assert script_metadata.loads(updated, block_type="marimo")["future"] == {
        "enabled": True
    }
    assert script_metadata.loads(updated) is None


def test_unset_removes_owned_values_and_legacy_aliases() -> None:
    header = '# /// script\n# [tool.marimo.display]\n# default_width = "full"\n# [tool.marimo.runtime]\n# sql_output = "native"\n# ///\n# /// marimo\n# [display]\n# notebook_width = "compact"\n# ///\n'
    updated = update_config_header(
        header, {}, unset=(("display", "notebook_width"),)
    )
    assert read_notebook_config(updated) == {
        "runtime": {"sql_output": "native"}
    }
    assert "width" not in updated
    assert script_metadata.loads(updated, block_type="marimo") is None


def test_owned_metadata_rejects_duplicate_blocks() -> None:
    block = script_metadata.wrap_block(
        '[runtime]\nsql_output = "native"', block_type="marimo"
    )
    with pytest.raises(ValueError, match="Multiple marimo"):
        read_notebook_config(block + "\n" + block)


@pytest.mark.parametrize("suffix", [".md", ".qmd"])
def test_markdown_keeps_dependency_and_notebook_metadata_separate(
    tmp_path: Path, suffix: str
) -> None:
    from marimo._convert.markdown.to_ir import extract_frontmatter

    path = tmp_path / ("notebook" + suffix)
    path.write_text(
        '---\npyproject: |\n  dependencies = ["marimo"] # keep\n  [tool.marimo.display]\n  notebook_width = "full"\n  [tool.marimo.runtime]\n  sql_output = "native"\nheader: |\n  # user preamble\nmarimo-version: 0.26.1\n---\n\n```python {.marimo}\nx = 1\n```\n'
    )
    notebook = AppFileManager(path)
    notebook.config_store.save_config(
        {"display": {"notebook_width": "compact"}}
    )
    frontmatter, _ = extract_frontmatter(path.read_text())
    assert 'dependencies = ["marimo"] # keep' in frontmatter["pyproject"]
    assert "display" not in frontmatter["pyproject"]
    assert "# user preamble" in frontmatter["header"]
    assert script_metadata.loads(frontmatter["header"]) is None
    assert script_metadata.loads(
        frontmatter["header"], block_type="marimo"
    ) == {"display": {"notebook_width": "compact"}}
    assert notebook.config_store.read() == {
        "display": {"notebook_width": "compact"},
        "runtime": {"sql_output": "native"},
    }
    python_source = notebook.to_code()
    assert script_metadata.loads(python_source)["dependencies"] == ["marimo"]
    assert read_notebook_config(python_source) == notebook.config_store.read()


@pytest.mark.parametrize("sandbox", [False, True])
@pytest.mark.parametrize("edit_settings", [False, True])
def test_creation_separates_notebook_settings_from_sandbox_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sandbox: bool,
    edit_settings: bool,
) -> None:
    from marimo._config.settings import GLOBAL_SETTINGS

    monkeypatch.setattr(GLOBAL_SETTINGS, "MANAGE_SCRIPT_METADATA", sandbox)
    notebook = AppFileManager(None)
    if edit_settings:
        notebook.save_app_config({"width": "full"})
    path = tmp_path / "notebook.py"
    notebook.rename(path)
    code = path.read_text()
    assert script_metadata.loads(code, block_type="marimo") == {
        "runtime": {"sql_output": "auto"},
        **({"display": {"notebook_width": "full"}} if edit_settings else {}),
    }
    if sandbox:
        assert script_metadata.loads(code)["dependencies"] == ["marimo"]
    else:
        assert script_metadata.loads(code) is None


@pytest.mark.parametrize("markdown", [False, True])
def test_migrating_last_legacy_setting_preserves_existing_script_block(
    markdown: bool,
) -> None:
    from marimo._utils import yaml
    from marimo._utils.inline_script_metadata import (
        get_headers_from_frontmatter,
    )

    header = (
        'pyproject: |\n  [tool.marimo.display]\n  notebook_width = "full"\n'
        if markdown
        else '# /// script\n# [tool.marimo.display]\n# notebook_width = "full"\n# ///'
    )
    updated = update_config_header(
        header, {"display": {"notebook_width": "compact"}}, markdown=markdown
    )
    assert read_notebook_config(updated, markdown=markdown) == {
        "display": {"notebook_width": "compact"}
    }
    if markdown:
        updated = get_headers_from_frontmatter(yaml.load(updated))["pyproject"]
    assert script_metadata.loads(updated) == {}


@pytest.mark.parametrize("suffix", [".py", ""])
@pytest.mark.parametrize("metadata", [False, True])
def test_script_reader_supports_extensionless_notebooks(
    tmp_path: Path, suffix: str, metadata: bool
) -> None:
    path = tmp_path / ("slurm_script" + suffix)
    header = (
        '# /// marimo\n# [runtime]\n# sql_output = "pandas"\n# ///\n'
        if metadata
        else ""
    )
    path.write_text(
        header
        + 'import marimo\napp = marimo.App(width="full", sql_output="native")\n'
    )
    assert ScriptConfigReader(str(path)).read() == {
        "display": {"notebook_width": "full"},
        "runtime": {"sql_output": "pandas" if metadata else "native"},
    }
