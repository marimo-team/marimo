# Copyright 2026 Marimo. All rights reserved.

from marimo._utils.generated_with import (
    contents_differ_excluding_generated_with,
)


def test_contents_differ_excluding_generated_with():
    """Test that __generated_with differences are ignored in content comparison."""

    # Test case 1: Only __generated_with differs
    original = """import marimo

__generated_with = "0.8.0"
app = marimo.App()

@app.cell
def test():
    return

if __name__ == "__main__":
    app.run()
"""

    generated = """import marimo

__generated_with = "0.9.0"
app = marimo.App()

@app.cell
def test():
    return

if __name__ == "__main__":
    app.run()
"""

    # Should return False (no meaningful differences)
    assert not contents_differ_excluding_generated_with(original, generated)


def test_contents_differ_with_real_changes():
    """Test that real code differences are detected."""

    original = """import marimo

__generated_with = "0.8.0"
app = marimo.App()

@app.cell
def test():
    x = 1
    return

if __name__ == "__main__":
    app.run()
"""

    generated = """import marimo

__generated_with = "0.9.0"
app = marimo.App()

@app.cell
def test():
    x = 2  # Changed value
    return

if __name__ == "__main__":
    app.run()
"""

    # Should return True (real differences exist)
    assert contents_differ_excluding_generated_with(original, generated)


def test_contents_no_generated_with():
    """Test comparison when no __generated_with line exists."""

    original = """import marimo

app = marimo.App()

@app.cell
def test():
    return
"""

    generated = """import marimo

app = marimo.App()

@app.cell
def test():
    return
"""

    # Should return False (identical content)
    assert not contents_differ_excluding_generated_with(original, generated)


def test_contents_mixed_generated_with():
    """Test when only one file has __generated_with."""

    original = """import marimo

app = marimo.App()

@app.cell
def test():
    return
"""

    generated = """import marimo

__generated_with = "0.9.0"
app = marimo.App()

@app.cell
def test():
    return
"""

    # Should return True (one has __generated_with, one doesn't)
    assert contents_differ_excluding_generated_with(original, generated)


def test_markdown_marimo_version_ignored():
    """Markdown notebooks record the version in frontmatter, not code."""

    original = """---
title: Notebook
marimo-version: 0.23.6
---

# Heading
"""

    generated = """---
title: Notebook
marimo-version: 0.23.13
---

# Heading
"""

    # Version-only frontmatter differences are not meaningful.
    assert not contents_differ_excluding_generated_with(original, generated)


def test_markdown_real_changes_still_detected():
    """Real markdown differences are still detected despite version stripping."""

    original = """---
marimo-version: 0.23.6
---

# Heading
"""

    generated = """---
marimo-version: 0.23.13
---

# Different heading
"""

    assert contents_differ_excluding_generated_with(original, generated)


def test_version_like_lines_in_cell_content_are_compared():
    for version in ('__generated_with = "1"', "marimo-version: 1"):
        original = f'{version}\ntext = """\n{version}\n"""'
        changed = f'{version}\ntext = """\n{version.replace("1", "2")}\n"""'
        assert contents_differ_excluding_generated_with(original, changed)
