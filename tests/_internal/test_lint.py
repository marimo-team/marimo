# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from marimo._cli.cli import check
from marimo._config.manager import UserConfigStore
from marimo._internal.lint import check_file

FIXTURES = Path(__file__).parents[1] / "_lint" / "test_files"


@pytest.fixture(autouse=True)
def isolate_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(UserConfigStore, "read", lambda _self: {})
    monkeypatch.chdir(tmp_path)


def test_check_file_matches_cli() -> None:
    path = FIXTURES / "cycle_dependencies.py"
    result = CliRunner().invoke(
        check, ["--format", "json", "--select", "MB", str(path)]
    )
    assert result.exit_code == 1, result.output

    issues = asyncio.run(check_file(path, select_rules=("MB",)))
    assert issues == json.loads(result.output)["issues"]


async def test_check_file_isolates_rule_selection(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.marimo.lint]\nselect = ["MF004"]\n'
    )
    path = FIXTURES / "mixed_issues.py"
    configured, breaking, ignored = await asyncio.gather(
        check_file(str(path)),
        check_file(path, select_rules=("MB",)),
        check_file(FIXTURES / "empty_cell_with_lint_config.py"),
    )
    assert {issue.get("code") for issue in configured} == {"MF004"}
    assert {issue.get("code") for issue in breaking} == {
        "MB001",
        "MB002",
        "MB003",
    }
    assert ignored == []


async def test_check_file_treats_path_literally(tmp_path: Path) -> None:
    path = tmp_path / "*.py"
    assert await check_file(path) == [
        {
            "type": "error",
            "filename": str(path),
            "error": f"File not found: {path}",
        }
    ]
