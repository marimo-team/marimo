from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from marimo._config.config import merge_default_config
from marimo._snippets.snippets import (
    Snippets,
    get_title_from_code,
    read_snippet_filenames,
    read_snippets,
)
from marimo._utils.platform import is_windows

TEST_DATA_DIR = str(Path(__file__).parent / "data")


def test_snippets(default_snippets: Snippets) -> None:
    assert len(default_snippets.snippets) > 0
    # All have titles
    for s in default_snippets.snippets:
        assert s.title
    # All have more than one section
    assert all(len(s.sections) > 1 for s in default_snippets.snippets)
    # All have a code section
    assert all(
        any(section.code for section in s.sections)
        for s in default_snippets.snippets
    )


def test_get_title_from_code_empty() -> None:
    assert get_title_from_code("") == ""


def test_get_title_from_code_with_title() -> None:
    code = "# This is a title\nprint('Hello, world!')"
    assert get_title_from_code(code) == "This is a title"


def test_get_title_from_code_without_title() -> None:
    code = "print('Hello, world!')"
    assert get_title_from_code(code) == ""


def test_get_title_from_code_with_multiple_titles() -> None:
    code = "# First title\nprint('Hello, world!')\n# Second title"
    assert get_title_from_code(code) == "First title"


def test_get_title_from_code_with_non_title_hashes() -> None:
    code = "print('# This is not a title')"
    assert get_title_from_code(code) == ""


def test_get_title_from_code_with_mo_md() -> None:
    code = "mo.md('# This is a title')"
    assert get_title_from_code(code) == "This is a title"
    code = 'mo.md("# This is a title")'
    assert get_title_from_code(code) == "This is a title"
    code = 'mo.md(r"""# This is a title""")'
    assert get_title_from_code(code) == "This is a title"


async def test_snippets_with_multiple_markdown_cells() -> None:
    """Regression test: all markdown cells should be rendered, not just the title."""
    config = merge_default_config(
        {
            "snippets": {
                "include_default_snippets": False,
                "custom_paths": [TEST_DATA_DIR],
            }
        }
    )
    snippets = await read_snippets(config)
    assert len(snippets.snippets) == 1
    snippet = snippets.snippets[0]
    assert snippet.title == "Multi Markdown Snippet"

    html_sections = [s for s in snippet.sections if s.html is not None]
    code_sections = [s for s in snippet.sections if s.html is None]

    # Both markdown cells should be rendered as HTML sections
    assert len(html_sections) == 2, (
        f"Expected 2 HTML sections (title + description), got {len(html_sections)}"
    )
    # The code cell should be rendered
    assert len(code_sections) == 1
    assert code_sections[0].code == "x = 1 + 1"
    # Markdown sections carry their source so they can be inserted too
    assert all(
        s.code is not None and s.code.startswith("mo.md(")
        for s in html_sections
    )
    # The title comes from the first markdown section
    assert snippet.title_section_id == html_sections[0].id


async def test_snippet_title_section_id_skips_leading_paragraph(
    tmp_path: Path,
) -> None:
    (tmp_path / "report.py").write_text(
        textwrap.dedent(
            """
            import marimo

            app = marimo.App()


            @app.cell
            def _():
                import marimo as mo
                return (mo,)


            @app.cell
            def _(mo):
                mo.md("Some intro text")
                return


            @app.cell
            def _(mo):
                mo.md("# Report")
                return


            @app.cell
            def _():
                x = 1
                return (x,)
            """
        )
    )
    config = merge_default_config(
        {
            "snippets": {
                "include_default_snippets": False,
                "custom_paths": [str(tmp_path)],
            }
        }
    )
    snippet = (await read_snippets(config)).snippets[0]
    title_section = next(
        s for s in snippet.sections if s.id == snippet.title_section_id
    )
    assert snippet.title == "Report"
    assert title_section.code == 'mo.md("# Report")'


total_snippets = len(list(read_snippet_filenames(True, [])))


@pytest.mark.xfail(condition=is_windows(), reason="flaky on Windows")
@pytest.mark.parametrize(
    ("include_default_snippets", "custom_paths", "expected_snippets"),
    [
        (True, [], total_snippets),
        (False, [], 0),
        (True, ["/notarealdirectory"], total_snippets),
        (False, ["/notarealdirectory"], 0),
        (False, ["marimo/_snippets/data"], total_snippets),
        (
            False,
            ["marimo/_snippets/data", "/notarealdirectory"],
            total_snippets,
        ),
    ],
)
def test_read_snippet_filenames(
    include_default_snippets: bool,
    custom_paths: list[str],
    expected_snippets: int,
) -> None:
    filenames = list(
        read_snippet_filenames(include_default_snippets, custom_paths)
    )
    assert total_snippets > 0
    assert len(filenames) == expected_snippets
    assert all(filename.endswith(".py") for filename in filenames)
    assert all("_snippets/data" in filename for filename in filenames)
