# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import subprocess
import sys
from textwrap import dedent
from typing import TYPE_CHECKING

import jedi

if TYPE_CHECKING:
    import pytest


def test_ui_exports_on_first_access() -> None:
    # Other tests import widgets during collection.
    subprocess.run(
        [
            sys.executable,
            "-c",
            dedent(
                """
                import sys
                from marimo import ui
                from marimo._cli import cli

                assert "marimo._export.file" not in sys.modules
                assert "marimo._plugins.ui._impl.chat.chat" not in sys.modules
                assert set(ui.__all__).issubset(dir(ui))
                from marimo._plugins.ui import *
                for name in ui.__all__:
                    assert globals()[name] is vars(ui)[name]
                assert slider(1, 10).value == 1
                """
            ),
        ],
        check=True,
    )


def test_ui_static_completions(monkeypatch: pytest.MonkeyPatch) -> None:
    from marimo import ui

    monkeypatch.setattr(jedi.settings, "auto_import_modules", [])
    script = jedi.Script("import marimo as mo\nmo.ui.")
    names = {completion.name for completion in script.complete()}

    assert set(ui.__all__) <= names
