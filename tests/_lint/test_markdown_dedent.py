# Copyright 2026 Marimo. All rights reserved.
"""Tests for markdown dedent lint rule."""

from marimo._ast.parse import parse_notebook
from tests._lint.utils import lint_notebook


def test_markdown_dedent_detection():
    """Test that markdown dedent rule detects indented markdown."""
    file = "tests/_lint/test_files/markdown_dedent.py"
    with open(file) as f:
        code = f.read()

    notebook = parse_notebook(code, filepath=file)
    errors = lint_notebook(notebook)

    # Should have MF007 errors for indented markdown cells
    mf007_errors = [e for e in errors if e.code == "MF007"]
    assert len(mf007_errors) > 0, "Should detect indented markdown"


def test_markdown_dedent_over_indent():
    """Test that correctly formatted markdown doesn't trigger the rule."""
    code = """
import marimo

__generated_with = "0.17.0"
app = marimo.App()


@app.cell
def _():
    import marimo as mo
    return (mo,)


@app.cell
def _(mo):
    mo.md(\"\"\"
# This is overly dedented

and incorrect.
\"\"\")
    return


if __name__ == "__main__":
    app.run()
"""
    notebook = parse_notebook(code, filepath="notebook.py")
    errors = lint_notebook(notebook, code)

    # Should not have MF007 errors for properly dedented markdown
    mf007_errors = [e for e in errors if e.code == "MF007"]
    assert len(mf007_errors) == 1, (
        "Should not flag correctly dedented markdown"
    )


def test_markdown_dedent_no_false_positives():
    """Test that correctly formatted markdown doesn't trigger the rule."""
    code = """
import marimo

__generated_with = "0.17.0"
app = marimo.App()


@app.cell
def _():
    import marimo as mo
    return (mo,)


@app.cell
def _(mo):
    mo.md(\"\"\"
    # Already dedented

    This is correct.
    \"\"\")
    return


if __name__ == "__main__":
    app.run()
"""
    notebook = parse_notebook(code, filepath="notebook.py")
    errors = lint_notebook(notebook, code)

    # Should not have MF007 errors for properly dedented markdown
    mf007_errors = [e for e in errors if e.code == "MF007"]
    assert len(mf007_errors) == 0, (
        "Should not flag correctly dedented markdown"
    )


def test_markdown_dedent_inline_comment_no_false_positive():
    """An inline comment after the call must not trigger the rule (#10976)."""
    code = '''
import marimo

__generated_with = "0.17.0"
app = marimo.App()


@app.cell
def _():
    import marimo as mo
    return (mo,)


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    A
    """)  # noqa: E501
    return


if __name__ == "__main__":
    app.run()
'''
    notebook = parse_notebook(code, filepath="notebook.py")
    errors = lint_notebook(notebook, code)

    mf007_errors = [e for e in errors if e.code == "MF007"]
    assert len(mf007_errors) == 0


def test_markdown_dedent_inline_comment_still_detects_indent():
    """An inline comment must not mask markdown that really needs dedenting."""
    code = '''
import marimo

__generated_with = "0.17.0"
app = marimo.App()


@app.cell
def _():
    import marimo as mo
    return (mo,)


@app.cell
def _(mo):
    mo.md(
        r"""
        A
        """
    )  # noqa: E501
    return


if __name__ == "__main__":
    app.run()
'''
    notebook = parse_notebook(code, filepath="notebook.py")
    errors = lint_notebook(notebook, code)

    mf007_errors = [e for e in errors if e.code == "MF007"]
    assert len(mf007_errors) == 1


def test_markdown_dedent_keeps_hard_line_break() -> None:
    """Trailing spaces that form a Markdown hard line break are kept."""
    code = '''
import marimo

__generated_with = "0.17.0"
app = marimo.App()


@app.cell
def _():
    import marimo as mo
    return (mo,)


@app.cell
def _(mo):
    mo.md(r"""
    first line{hard_break}
    second line
    """)
    return


if __name__ == "__main__":
    app.run()
'''.replace("{hard_break}", "  ")
    notebook = parse_notebook(code, filepath="notebook.py")
    assert notebook is not None
    errors = lint_notebook(notebook, code)

    mf007_errors = [e for e in errors if e.code == "MF007"]
    assert len(mf007_errors) == 0


def test_markdown_dedent_no_false_positive_after_line_separator():
    """Regression test for #12026: a cell containing \u2028 in a string
    must not shift the AST-indexed line window used for the markdown
    cell below it, which would falsely flag it as overly dedented."""
    code = """
import marimo

__generated_with = "0.17.0"
app = marimo.App()


@app.cell
def _():
    s = "a\u2028b"
    return (s,)


@app.cell
def _(mo):
    mo.md(\"""
    # Already dedented

    This is correct.
    \"\"")
    return


if __name__ == "__main__":
    app.run()
"""
    notebook = parse_notebook(code, filepath="notebook.py")
    errors = lint_notebook(notebook, code)

    mf007_errors = [e for e in errors if e.code == "MF007"]
    assert mf007_errors == []
