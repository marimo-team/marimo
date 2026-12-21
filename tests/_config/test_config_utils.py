# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest

from marimo._config.utils import (
    CONFIG_FILENAME,
    get_or_create_user_config_path,
    get_user_config_path,
    is_trusted_user_config_path,
)
from marimo._utils.xdg import marimo_config_path


@contextmanager
def _mock_file_exists(
    exists: str | list[str] | None = None,
    doesnt_exist: str | list[str] | None = None,
):
    if isinstance(exists, str):
        exists = [exists]
    if isinstance(doesnt_exist, str):
        doesnt_exist = [doesnt_exist]

    isfile = os.path.isfile

    def mock_exists(check_path: str) -> bool:
        if (exists is not None) and (check_path in exists):
            return True
        if (doesnt_exist is not None) and (check_path in doesnt_exist):
            return False
        return isfile(check_path)

    def mock_path_is_file(self: Path) -> bool:
        return mock_exists(str(self))

    with (
        mock.patch(
            "marimo._config.utils.os.path.isfile",
            side_effect=mock_exists,
        ),
        mock.patch.object(Path, "is_file", mock_path_is_file),
    ):
        yield


def test_get_config_path():
    xdg_config_path = str(marimo_config_path())
    home_config_path = str(Path("~/.marimo.toml").expanduser())

    get_user_config_path.cache_clear()

    # If neither config exists, return None
    with _mock_file_exists(doesnt_exist=[xdg_config_path, home_config_path]):
        found_config_path = get_user_config_path()
        assert found_config_path is None

    get_user_config_path.cache_clear()

    # If only XDG path exists, use XDG path
    with _mock_file_exists(
        exists=xdg_config_path, doesnt_exist=home_config_path
    ):
        found_config_path = get_user_config_path()
        assert found_config_path == xdg_config_path

    get_user_config_path.cache_clear()

    # If both config paths exist, XDG config takes precedence
    with _mock_file_exists(exists=[xdg_config_path, home_config_path]):
        found_config_path = get_user_config_path()
        assert found_config_path == xdg_config_path


def test_get_or_create_config_path():
    with (
        tempfile.TemporaryDirectory() as temp_dir,
        mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": temp_dir}),
    ):
        # Use temp dir to avoid creating stray xdg config.
        # Still creates home one though, unfortunately.
        xdg_config_path = str(Path(temp_dir) / "marimo/marimo.toml")
        home_config_path = str(Path("~/.marimo.toml").expanduser())

        get_user_config_path.cache_clear()

        # If neither config exists, XDG config should be created and used
        with _mock_file_exists(
            doesnt_exist=[xdg_config_path, home_config_path]
        ):
            found_config_path = get_or_create_user_config_path()
            assert found_config_path == xdg_config_path

        get_user_config_path.cache_clear()

        # If only XDG path exists, use XDG path
        with _mock_file_exists(
            exists=xdg_config_path, doesnt_exist=home_config_path
        ):
            found_config_path = get_or_create_user_config_path()
            assert found_config_path == xdg_config_path

        get_user_config_path.cache_clear()

        # If both config paths exist, XDG config takes precedence
        with _mock_file_exists(exists=[xdg_config_path, home_config_path]):
            found_config_path = get_or_create_user_config_path()
            assert found_config_path == xdg_config_path


def test_get_or_create_config_path_handles_oserror():
    """Test that get_or_create_user_config_path handles OSError gracefully.

    This can happen on Windows when os.path.realpath(os.getcwd()) fails due to:
    - Deleted directory
    - Permission issues
    - UNC path problems
    - Special characters in path

    See issue #7502
    """
    with (
        tempfile.TemporaryDirectory() as temp_dir,
        mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": temp_dir}),
    ):
        # Use temp dir to avoid creating stray xdg config
        xdg_config_path = str(Path(temp_dir) / "marimo/marimo.toml")

        get_user_config_path.cache_clear()

        # Discovery errors must still allow creating the XDG config.
        with mock.patch(
            "marimo._config.utils.get_user_config_path",
            side_effect=OSError("Failed to canonicalize path"),
        ):
            # Should handle the error gracefully and return XDG config path
            found_config_path = get_or_create_user_config_path()
            assert found_config_path == xdg_config_path
            # Verify the config file was created
            assert Path(found_config_path).exists()


@pytest.mark.parametrize("legacy_exists", [False, True])
def test_user_config_ignores_workspace_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy_exists: bool
) -> None:
    home = tmp_path / "home"
    workspace = home / "project" / "nested"
    workspace.mkdir(parents=True)
    for directory in (tmp_path, workspace.parent, workspace):
        (directory / ".marimo.toml").touch()
        (directory / "marimo.toml").touch()
    legacy = home / ".marimo.toml"
    if legacy_exists:
        legacy.touch()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(workspace)
    get_user_config_path.cache_clear()
    try:
        assert get_user_config_path() == (
            str(legacy) if legacy_exists else None
        )
        expected = legacy if legacy_exists else marimo_config_path()
        assert get_or_create_user_config_path() == str(expected)
        assert expected.is_file()
    finally:
        get_user_config_path.cache_clear()


class TestIsTrustedUserConfigPath:
    """Only user-owned files may carry security-sensitive settings."""

    def test_xdg_config_path_is_trusted(self) -> None:
        assert is_trusted_user_config_path(str(marimo_config_path()))

    def test_home_marimo_toml_is_trusted(self) -> None:
        home = os.path.expanduser("~")
        assert is_trusted_user_config_path(os.path.join(home, CONFIG_FILENAME))

    def test_workspace_marimo_toml_is_untrusted(self, tmp_path: Path) -> None:
        assert not is_trusted_user_config_path(str(tmp_path / CONFIG_FILENAME))

    def test_subdir_marimo_toml_under_home_is_untrusted(self) -> None:
        # Under the home tree, but not the home directory itself.
        home = os.path.expanduser("~")
        nested = os.path.join(home, "some_repo", CONFIG_FILENAME)
        assert not is_trusted_user_config_path(nested)
