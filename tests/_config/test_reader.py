from __future__ import annotations

import copy
import os
import tempfile
from pathlib import Path
from unittest.mock import mock_open, patch

import pytest

from marimo._config.reader import (
    _get_tool_dict,
    find_nearest_pyproject_toml,
    read_marimo_config,
    read_pyproject_marimo_config,
    sanitize_pyproject_dict,
    sanitize_script_metadata_config,
)
from marimo._utils.toml import toml_reader


def test_read_toml():
    toml_content = b"""
    [section]
    key = "value"
    """
    with patch("builtins.open", mock_open(read_data=toml_content)):
        result = toml_reader.read("dummy.toml")
        assert result == {"section": {"key": "value"}}


def test_read_marimo_config():
    config_content = b"""
    [formatting]
    line_length = 79

    [save]
    autosave_delay = 1000
    format_on_save = true
    autosave = "after_delay"

    [novalidate]
    old_keys_are_ok = true
    """
    with patch("builtins.open", mock_open(read_data=config_content)):
        result = read_marimo_config("marimo.toml")
        assert result == {
            "formatting": {"line_length": 79},
            "save": {
                "autosave_delay": 1000,
                "format_on_save": True,
                "autosave": "after_delay",
            },
            "novalidate": {"old_keys_are_ok": True},
        }


def test_read_pyproject_config_with_marimo_section(tmp_path: Path):
    pyproject_content = """
    [tool.marimo]
    formatting = {line_length = 79}

    [tool.marimo.save]
    autosave_delay = 1000
    format_on_save = true
    autosave = "after_delay"

    [tool.marimo.novalidate]
    old_keys_are_ok = true
    """
    pyproject_path = tmp_path / "pyproject.toml"
    pyproject_path.write_text(pyproject_content)
    nearest_pyproject_toml = find_nearest_pyproject_toml(tmp_path)
    assert nearest_pyproject_toml is not None
    result = read_pyproject_marimo_config(nearest_pyproject_toml)
    assert result == {
        "formatting": {"line_length": 79},
        "save": {
            "autosave_delay": 1000,
            "format_on_save": True,
            "autosave": "after_delay",
        },
        "novalidate": {"old_keys_are_ok": True},
    }


def test_read_pyproject_config_without_marimo_section(tmp_path: Path):
    pyproject_content = """
    [tool.idk]
    name = "foo"
    """
    pyproject_path = tmp_path / "pyproject.toml"
    pyproject_path.write_text(pyproject_content)
    nearest_pyproject_toml = find_nearest_pyproject_toml(tmp_path)
    assert nearest_pyproject_toml is not None
    result = read_pyproject_marimo_config(nearest_pyproject_toml)
    assert result is None


def test_read_pyproject_config_invalid_marimo_section(tmp_path: Path):
    pyproject_content = """
    [tool]
    marimo = "invalid"
    """
    pyproject_path = tmp_path / "pyproject.toml"
    pyproject_path.write_text(pyproject_content)
    nearest_pyproject_toml = find_nearest_pyproject_toml(tmp_path)
    assert nearest_pyproject_toml is not None
    result = read_pyproject_marimo_config(nearest_pyproject_toml)
    assert result is None


def test_get_tool_dict_rejects_non_table():
    with pytest.raises(ValueError, match="'tool' must be a table"):
        _get_tool_dict({"tool": "invalid"})


def test_read_pyproject_config_no_file(tmp_path: Path):
    nearest_pyproject_toml = find_nearest_pyproject_toml(tmp_path)
    assert nearest_pyproject_toml is None


def test_find_nearest_pyproject_toml():
    with tempfile.TemporaryDirectory() as temp_dir:
        parent_dir = os.path.join(temp_dir, "parent")
        os.makedirs(parent_dir)
        pyproject_path = os.path.join(parent_dir, "pyproject.toml")
        with open(pyproject_path, "w") as f:
            f.write("")

        start_path = os.path.join(parent_dir, "child")
        os.makedirs(start_path)
        result = find_nearest_pyproject_toml(start_path)
        assert result == Path(pyproject_path)


def test_find_nearest_pyproject_toml_not_found():
    with tempfile.TemporaryDirectory() as temp_dir:
        result = find_nearest_pyproject_toml(temp_dir)
        assert result is None


def test_find_nearest_pyproject_toml_permission_error():
    with patch("pathlib.Path.exists") as mock_exists:
        mock_exists.side_effect = PermissionError("Permission denied")
        result = find_nearest_pyproject_toml("/some/path")
        assert result is None


def test_read_toml_invalid_content():
    invalid_toml = b"""
    [invalid
    key = value
    """

    with patch("builtins.open", mock_open(read_data=invalid_toml)):
        with pytest.raises(toml_reader.decode_error):
            toml_reader.read("dummy.toml")


def test_read_toml_invalid_utf8_encoding():
    invalid_utf8 = b"\xbf\xbf\xbf"

    with patch("builtins.open", mock_open(read_data=invalid_utf8)):
        with pytest.raises((toml_reader.decode_error, UnicodeDecodeError)):
            toml_reader.read("dummy.toml")


def test_sanitize_pyproject_dict_strips_multiple_key_paths():
    """A missing intermediate segment for one key_path must not prevent
    later key_paths from being processed."""
    pyproject_dict = {
        "tool": {
            "marimo": {
                # No "runtime" section at all.
                "experimental": {"isolate_apps": True, "markdown": True},
            }
        }
    }

    result = sanitize_pyproject_dict(
        pyproject_dict,
        (
            ("tool", "marimo", "runtime", "auto_instantiate"),
            ("tool", "marimo", "experimental", "isolate_apps"),
        ),
    )

    assert "isolate_apps" not in result["tool"]["marimo"]["experimental"]
    assert result["tool"]["marimo"]["experimental"] == {"markdown": True}


def test_script_metadata_sanitization_preserves_input() -> None:
    metadata = {
        "tool": {
            "marimo": {
                "runtime": {"sql_output": "native", "auto_instantiate": False},
                "display": {"custom_css": ["theme.css"]},
                "ai": {"enabled": True},
                "experimental": {"isolate_apps": True},
            }
        }
    }
    original = copy.deepcopy(metadata)
    assert sanitize_script_metadata_config(metadata) == {
        "runtime": {"sql_output": "native"},
        "display": {"custom_css": ["theme.css"]},
        "experimental": {},
    }
    assert metadata == original
