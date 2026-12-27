from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from marimo._config.manager import get_default_config_manager
from marimo._config.utils import get_user_config_path

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


@pytest.fixture
def workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    home = tmp_path / "home"
    project = home / "project"
    project.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(project)
    get_user_config_path.cache_clear()
    yield project
    get_user_config_path.cache_clear()


@pytest.mark.parametrize("filename", ["marimo.toml", "pyproject.toml"])
def test_project_layers_paths_and_user_writes(
    workspace: Path, filename: str
) -> None:
    user = workspace.parent / ".marimo.toml"
    user.write_text(
        '[display]\ntheme = "light"\n[save]\nautosave_delay = 1200\n'
    )
    ancestor = workspace.parent / "marimo.toml"
    ancestor.write_text("[formatting]\nline_length = 60\n")
    config = workspace / filename
    settings = (
        '[display]\ntheme = "dark"\ncustom_css = ["style.css"]\n'
        '[runtime]\npythonpath = ["src"]\ndotenv = ["project.env"]\n'
        '[keymap]\nvimrc = "editor.vim"\n'
        '[signing]\nprivate_key_path = "untrusted.key"\n'
        '[cache]\nverification = "strict"\n'
    )
    config.write_text(
        "\n".join(
            line.replace("[", "[tool.marimo.", 1)
            if line.startswith("[")
            else line
            for line in settings.splitlines()
        )
        if filename == "pyproject.toml"
        else settings
    )
    original = config.read_bytes()
    manager = get_default_config_manager(current_path=None)
    resolved = manager.get_config_with_sources(hide_secrets=False)
    assert {
        "theme": resolved.config["display"]["theme"],
        "css": resolved.config["display"]["custom_css"],
        "runtime": {
            key: resolved.config["runtime"][key]
            for key in ("pythonpath", "dotenv")
        },
        "vimrc": resolved.config["keymap"]["vimrc"],
        "delay": resolved.config["save"]["autosave_delay"],
        "line_length": resolved.config["formatting"]["line_length"],
        "signing": resolved.config["signing"],
        "verification": resolved.config["cache"]["verification"],
        "theme_source": resolved.origins[("display", "theme")],
        "delay_source": resolved.origins[("save", "autosave_delay")],
    } == {
        "theme": "dark",
        "css": [str(workspace / "style.css")],
        "runtime": {
            "pythonpath": [str(workspace / "src")],
            "dotenv": [str(workspace / "project.env")],
        },
        "vimrc": str(workspace / "editor.vim"),
        "delay": 1200,
        "line_length": 79,
        "signing": {"private_key_path": None, "trusted_signers": {}},
        "verification": "off",
        "theme_source": config,
        "delay_source": user,
    }
    manager.save_config({"display": {"theme": "light"}})
    assert config.read_bytes() == original
    assert manager.get_config().display.theme == "dark"
    assert manager.get_user_config().display.theme == "light"


@pytest.mark.parametrize("script_override", [False, True])
def test_project_discovery_uses_cwd_with_notebook_elsewhere(
    workspace: Path,
    tmp_path: Path,
    script_override: bool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (workspace / "marimo.toml").write_text('[display]\ntheme = "dark"\n')
    other = tmp_path / "other"
    other.mkdir()
    (other / "marimo.toml").write_text('[display]\ntheme = "light"\n')
    notebook = other / "app.py"
    notebook.write_text(
        '# /// script\n# [tool.marimo.display]\n# theme = "system"\n# ///\n'
        if script_override
        else ""
    )
    manager = get_default_config_manager(current_path=str(notebook))
    assert manager.get_config().display.theme == (
        "system" if script_override else "dark"
    )
    monkeypatch.setenv("MARIMO_DISPLAY_THEME", "light")
    assert manager.get_config().display.theme == "light"


@pytest.mark.parametrize("filename", ["marimo.toml", "pyproject.toml"])
def test_malformed_project_does_not_fall_back_to_ancestor(
    workspace: Path, filename: str, caplog: pytest.LogCaptureFixture
) -> None:
    (workspace.parent / "marimo.toml").write_text(
        '[display]\ntheme = "dark"\n'
    )
    (workspace / filename).write_text("[invalid")
    manager = get_default_config_manager(current_path=None)
    assert manager.get_config().display.theme == "light"
    assert (
        f"Could not load project configuration from {workspace / filename}"
        in caplog.text
    )
