# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import unittest
from dataclasses import asdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

import pytest

from marimo._cli.pair.prompts import load_prompt_templates
from marimo._config.config_schema import DisplayConfig
from marimo._schemas.session import (
    VERSION,
    Cell,
    DataOutput,
    NotebookSessionMetadata,
    NotebookSessionV1,
)
from marimo._server.templates.api import (
    render_notebook,
    render_static_notebook,
)
from tests._server.templates.utils import parse_mount_config


def test_render_notebook_tolerates_invalid_config() -> None:
    config = {"display": {"theme": "invalid", "code_editor_font_size": 18}}
    html = render_notebook(
        code="import marimo\napp = marimo.App()", mode="edit", config=config
    )
    assert (
        parse_mount_config(html)["config"]["display"]
        == DisplayConfig(code_editor_font_size=18).to_dict()
    )
    assert config == {
        "display": {"theme": "invalid", "code_editor_font_size": 18}
    }


@pytest.mark.parametrize(
    ("editable", "command"),
    [(True, "uv run marimo"), (False, "uvx marimo@latest")],
)
def test_pair_cli_config_uses_installation_command(
    monkeypatch: pytest.MonkeyPatch, editable: bool, command: str
) -> None:
    monkeypatch.setattr(
        "marimo._cli.pair.prompts.is_editable", lambda _: editable
    )
    html = render_notebook(
        code="import marimo\napp = marimo.App()", mode="edit"
    )
    assert parse_mount_config(html)["pairConfig"] == {
        "command": command,
        "templates": asdict(load_prompt_templates()),
        "hostEnabled": True,
    }


def test_read_mode_disables_agent_aware_ui() -> None:
    html = render_notebook(
        code="import marimo\napp = marimo.App()", mode="read"
    )
    assert parse_mount_config(html)["pairConfig"]["hostEnabled"] is False


class TestRenderNotebook(unittest.TestCase):
    def setUp(self) -> None:
        self.code = """
import marimo as mo

app = mo.App()

@app.cell
def __():
    import marimo as mo
    return mo,

@app.cell
def __(mo):
    mo.md("Hello, World!")
    return

if __name__ == "__main__":
    app.run()
"""

    def test_render_notebook_edit_mode(self) -> None:
        html = render_notebook(code=self.code, mode="edit")
        assert "<html" in html
        assert "</html>" in html

    def test_render_notebook_read_mode(self) -> None:
        html = render_notebook(code=self.code, mode="read")
        assert "<html" in html

    def test_render_notebook_with_filename(self) -> None:
        html = render_notebook(
            code=self.code, mode="edit", filename="test_notebook.py"
        )
        assert "test_notebook.py" in html

    def test_render_notebook_with_config(self) -> None:
        html = render_notebook(
            code=self.code,
            mode="edit",
            config={"completion": {"activate_on_typing": False}},
        )
        assert "activate_on_typing" in html

    def test_render_notebook_with_runtime_config(self) -> None:
        html = render_notebook(
            code=self.code,
            mode="edit",
            runtime_config=[{"url": "wss://example.com"}],
        )
        assert "wss://example.com" in html

    def test_render_notebook_with_custom_css(self) -> None:
        custom_css = "body { background-color: red; }"
        html = render_notebook(
            code=self.code, mode="edit", custom_css=custom_css
        )
        assert custom_css in html


class TestRenderStaticNotebook(unittest.TestCase):
    def setUp(self) -> None:
        self.code = """
import marimo as mo

app = mo.App()

@app.cell
def __():
    import marimo as mo
    return mo,

@app.cell
def __(mo):
    mo.md("Hello, World!")
    return

if __name__ == "__main__":
    app.run()
"""
        self.session_snapshot = NotebookSessionV1(
            version=VERSION,
            metadata=NotebookSessionMetadata(marimo_version="0.1.0"),
            cells=[
                Cell(
                    id="cell1",
                    code_hash="abc123",
                    outputs=[
                        DataOutput(
                            type="data",
                            data={"text/plain": "Hello, World!"},
                        )
                    ],
                    console=[],
                ),
            ],
        )

    def test_render_static_notebook(self) -> None:
        html = render_static_notebook(
            code=self.code,
            session_snapshot=self.session_snapshot,
            layout={"type": "slides", "data": {"deck": {}}},
        )
        assert "<html" in html
        assert parse_mount_config(html)["layout"] == {
            "type": "slides",
            "data": {"deck": {}},
        }

    def test_render_static_notebook_tolerates_invalid_config(self) -> None:
        html = render_static_notebook(
            code=self.code,
            session_snapshot=self.session_snapshot,
            config={
                "display": {"theme": "invalid", "code_editor_font_size": 18}
            },
        )
        assert (
            parse_mount_config(html)["config"]["display"]
            == DisplayConfig(code_editor_font_size=18).to_dict()
        )

    def test_render_static_notebook_validates_layout(self) -> None:
        html = render_static_notebook(
            code=self.code,
            session_snapshot=self.session_snapshot,
            layout={"type": "slides", "data": {}, "future": True},
        )
        assert parse_mount_config(html)["layout"] == {
            "type": "slides",
            "data": {},
        }

        for layout in (
            {"data": {}},
            {"type": 1, "data": {}},
            {"type": "slides", "data": []},
        ):
            html = render_static_notebook(
                code=self.code,
                session_snapshot=self.session_snapshot,
                layout=layout,
            )
            assert parse_mount_config(html)["layout"] is None

    def test_render_static_notebook_with_filename(self) -> None:
        html = render_static_notebook(
            code=self.code,
            filename="test_notebook.py",
            session_snapshot=self.session_snapshot,
        )
        assert "test_notebook.py" in html

    def test_render_static_notebook_include_code(self) -> None:
        html_with_code = render_static_notebook(
            code=self.code,
            include_code=True,
            session_snapshot=self.session_snapshot,
        )
        html_without_code = render_static_notebook(
            code=self.code,
            include_code=False,
            session_snapshot=self.session_snapshot,
        )
        assert "import marimo as mo" in html_with_code
        assert '<marimo-code hidden=""></marimo-code>' in html_without_code


def test_source_metadata_controls_width_and_sanitized_css(
    tmp_path: Path,
) -> None:
    css = tmp_path / "theme.css"
    css.write_text("body { color: purple; } </style><script>bad()</script>")
    code = '# /// script\n# [tool.marimo.display]\n# notebook_width = "full"\n# custom_css = ["theme.css"]\n# html_head_file = "head.html"\n# ///\nimport marimo\napp = marimo.App(width="compact")\n'
    (tmp_path / "head.html").write_text(
        '<meta name="custom-head" content="example">'
    )
    html = render_notebook(
        code=code, filename=str(tmp_path / "notebook.py"), mode="edit"
    )
    assert '"notebook_width": "full"' in html
    assert "body { color: purple; }" in html
    assert "</style><script>bad()" not in html
    assert '<meta name="custom-head"' not in html
    html = render_notebook(
        code=code, filename=str(tmp_path / "notebook.py"), mode="read"
    )
    assert '<meta name="custom-head"' in html


def test_metadata_can_disable_inherited_assets(tmp_path: Path) -> None:
    (tmp_path / "theme.css").write_text("body { color: purple; }")
    (tmp_path / "head.html").write_text(
        '<meta name="custom-head" content="example">'
    )
    code = '# /// script\n# [tool.marimo.display]\n# custom_css = []\n# html_head_file = ""\n# ///\nimport marimo\napp = marimo.App()\n'
    html = render_notebook(
        code=code,
        filename=str(tmp_path / "notebook.py"),
        mode="read",
        config={
            "display": {
                "custom_css": ["theme.css"],
                "html_head_file": "head.html",
            }
        },
    )
    assert "color: purple" not in html
    assert '<meta name="custom-head"' not in html
