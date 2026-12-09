"""Tests for token-aware smart_dedent and fixed_dedent."""

from __future__ import annotations

import sys

import pytest

from marimo._ast.app import App
from marimo._ast.dedent import (
    fixed_dedent,
    smart_dedent,
    split_source_lines,
)
from marimo._ast.parse import parse_notebook
from tests.utils import assert_call_counts


class TestSplitSourceLines:
    def test_default_drops_terminators(self):
        assert split_source_lines("a\nb\n") == ["a", "b", ""]

    def test_normalizes_carriage_returns(self):
        assert split_source_lines("a\r\nb\rc") == ["a", "b", "c"]

    def test_keepends_roundtrips(self):
        for text in ["a\n  b\n", "a\r\nb", "a\rb\n", "x = 1", "", "a\n\nb"]:
            assert "".join(split_source_lines(text, keepends=True)) == text

    def test_keepends_preserves_terminators(self):
        assert split_source_lines("a\r\nb\n", keepends=True) == [
            "a\r\n",
            "b\n",
            "",
        ]

    def test_keepends_element_count_matches_default(self):
        for text in ["a\nb\n", "a\r\nb", "a\rb\n", "x = 1", "", "a\n\nb"]:
            assert len(split_source_lines(text, keepends=True)) == len(
                split_source_lines(text)
            )


class TestSmartDedent:
    def test_basic_dedent(self):
        assert smart_dedent("    x = 1\n    y = 2\n") == "x = 1\ny = 2\n"

    def test_no_indent_noop(self):
        code = "x = 1\ny = 2\n"
        assert smart_dedent(code) == code

    def test_multiline_string_interior_preserved(self):
        code = '    x = """line0\n  two_spaces\n    four_spaces\n      six_spaces"""\n'
        result = smart_dedent(code)
        assert (
            result
            == 'x = """line0\n  two_spaces\n    four_spaces\n      six_spaces"""\n'
        )

    def test_fstring_interior_preserved(self):
        code = '    name = "world"\n    x = f"""hello\n  indented line\n    more indented"""\n'
        result = smart_dedent(code)
        assert "  indented line" in result
        assert "    more indented" in result
        assert result.startswith('name = "world"')

    def test_nested_fstring_interior_preserved(self):
        code = (
            '    s = f"""\n'
            "header\n"
            "{f'{x:.2f}'}\n"
            "    indented\n"
            '"""\n'
            "    y = 1\n"
        )
        assert smart_dedent(code) == (
            's = f"""\nheader\n{f\'{x:.2f}\'}\n    indented\n"""\ny = 1\n'
        )

    @pytest.mark.skipif(
        sys.version_info < (3, 12),
        reason="PEP 701 nested f-string syntax requires Python 3.12+",
    )
    def test_nested_fstring_pep701_variants_preserved(self):
        # Same-quote nesting, multiple sequential nested f-strings, and
        # format-spec nesting.
        code = (
            '    s = f"""\n'
            "header\n"
            '{f"{a:.2f}"}\n'
            "    mid_indented\n"
            '{b:{f">{w}"}}\n'
            "    end_indented\n"
            '"""\n'
            "    y = 1\n"
        )
        assert smart_dedent(code) == (
            's = f"""\n'
            "header\n"
            '{f"{a:.2f}"}\n'
            "    mid_indented\n"
            '{b:{f">{w}"}}\n'
            "    end_indented\n"
            '"""\n'
            "y = 1\n"
        )

        # Multiline nested f-string inside multiline outer f-string.
        nested_multiline = (
            '    s = f"""\n'
            "outer0\n"
            "{f'''\n"
            "inner0\n"
            "    inner4\n"
            "'''}\n"
            "    outer4\n"
            '"""\n'
            "    y = 1\n"
        )
        assert smart_dedent(nested_multiline) == (
            's = f"""\n'
            "outer0\n"
            "{f'''\n"
            "inner0\n"
            "    inner4\n"
            "'''}\n"
            "    outer4\n"
            '"""\n'
            "y = 1\n"
        )

        # Single-line outer f-string containing a multiline inner f-string.
        single_outer = (
            "    s = f\"prefix {f'''\ninner0\n    inner4\n'''}\"\n    y = 1\n"
        )
        assert smart_dedent(single_outer) == (
            "s = f\"prefix {f'''\ninner0\n    inner4\n'''}\"\ny = 1\n"
        )

    def test_nested_fstring_deeper_indent_dedents_with_code(self):
        code = (
            "    def f(x):\n"
            '        s = f"""\n'
            "            {f'{x:.2f}'}\n"
            "            hello\n"
            '        """\n'
            "        return s\n"
        )
        assert smart_dedent(code) == (
            "def f(x):\n"
            '    s = f"""\n'
            "        {f'{x:.2f}'}\n"
            "        hello\n"
            '    """\n'
            "    return s\n"
        )

    @pytest.mark.skipif(
        sys.version_info < (3, 14),
        reason="PEP 750 t-strings require Python 3.14+",
    )
    def test_nested_tstring_interior_preserved(self):
        code = '    t = t"""\nheader\n{t"{x}"}\n    indented\n"""\n    y = 1\n'
        assert smart_dedent(code) == (
            't = t"""\nheader\n{t"{x}"}\n    indented\n"""\ny = 1\n'
        )

    def test_raw_string_interior_preserved(self):
        code = '    x = r"""line0\n  raw content\n    more raw"""\n'
        result = smart_dedent(code)
        assert "  raw content" in result
        assert "    more raw" in result

    def test_docstring_content_at_column_zero(self):
        code = '    def f():\n        """Cell to compute sum\ne.g. a=1; b=2\nfoo\n"""\n        return a + b\n'
        result = smart_dedent(code)
        assert "e.g. a=1; b=2" in result
        assert result.startswith("def f():")

    def test_single_line_string_not_protected(self):
        code = "    x = 'hello world'\n    y = 2\n"
        assert smart_dedent(code) == "x = 'hello world'\ny = 2\n"

    def test_mixed_code_and_multiline_string_deeper_indent(self):
        # String block indented MORE than surrounding code (block_min >=
        # base_shift) participates in the same dedent, preserving its own
        # internal alignment between SELECT and FROM.
        code = '    def f():\n        sql = """\n            SELECT *\n            FROM t\n        """\n        return sql\n'
        result = smart_dedent(code)
        assert result.startswith("def f():")
        assert "        SELECT *" in result
        assert "        FROM t" in result

    def test_multiline_string_under_indented_relative_to_code(self):
        # String block indented LESS than the surrounding code in places
        # (block_min < base_shift) is left fully untouched, since it can't
        # safely absorb the same dedent without losing structure.
        code = '    def f():\n        text = """\n  shallow\n            deep\n        """\n        return text\n'
        result = smart_dedent(code)
        assert result.startswith("def f():")
        assert "  shallow" in result
        assert "            deep" in result

    def test_top_level_function_with_multiline_docstring(self):
        # Already at zero indent — no-op
        code = '@app.function\ndef foo():\n    """I wonder what\nHappens to this ?\n"""\n    return ...\n'
        result = smart_dedent(code)
        assert result == code

    def test_indented_top_level_function_with_docstring(self):
        code = '    @app.function\n    def foo():\n        """Also wonder what\nHappens to that ?\n"""\n        return ...\n'
        result = smart_dedent(code)
        assert result.startswith("@app.function")
        assert "Happens to that ?" in result

    def test_under_indented_docstring_preserved(self):
        # Docstring under-indented relative to the code (a line with only two
        # spaces) is left completely untouched; only the code is dedented.
        code = (
            '    """Cell to compute sum\n'
            "  e.g. a=1; b=2\n"
            "    foo\n"
            '    """\n'
            "    a + b\n"
        )
        assert smart_dedent(code) == (
            '"""Cell to compute sum\n'
            "  e.g. a=1; b=2\n"
            "    foo\n"
            '    """\n'
            "a + b\n"
        )

    def test_blank_line_in_docstring_preserved(self):
        # A blank line inside an in-step docstring keeps its newline instead of
        # being swallowed (the line block is still dedented with the code).
        code = '    """hello\n\n    world\n    """\n    x = 1\n'
        assert smart_dedent(code) == '"""hello\n\nworld\n"""\nx = 1\n'

    def test_unindent_mismatch_falls_back(self):
        # tokenize raises IndentationError (a SyntaxError, not a TokenError)
        # for a dedent to an unestablished level. Fall back, don't raise.
        code = "    def f():\n            x = 1\n        f():\n"
        assert smart_dedent(code) == "def f():\n        x = 1\n    f():\n"


class TestFixedDedent:
    def test_basic(self):
        assert fixed_dedent("    x = 1\n    y = 2") == "x = 1\ny = 2"

    def test_inconsistent_indentation(self):
        result = fixed_dedent("    x = 1\ny = 2")
        assert result == "x = 1\ny = 2"

    def test_multiline_string_preserved(self):
        code = '    x = """line0\n  two_spaces\n    four_spaces"""\n'
        result = fixed_dedent(code)
        assert "  two_spaces" in result
        assert "    four_spaces" in result

    def test_fstring_preserved(self):
        code = '    x = f"""hello\n  indented\n    more"""\n'
        result = fixed_dedent(code)
        assert "  indented" in result
        assert "    more" in result

    def test_nested_fstring_preserved(self):
        code = (
            '    mo.md(f"""\n'
            "# Title\n\n"
            "Value: {f'{x:.2f}'}\n\n"
            "    indented_code_block()\n"
            '""")\n'
        )
        assert fixed_dedent(code) == (
            'mo.md(f"""\n'
            "# Title\n\n"
            "Value: {f'{x:.2f}'}\n\n"
            "    indented_code_block()\n"
            '""")'
        )

    @pytest.mark.skipif(
        sys.version_info < (3, 12),
        reason="PEP 701 same-quote nested f-strings require Python 3.12+",
    )
    def test_nested_fstring_same_quotes_preserved(self):
        code = (
            '    mo.md(f"""\n'
            "# Title\n\n"
            'Value: {f"{x:.2f}"}\n\n'
            "    indented_code_block()\n"
            '""")\n'
        )
        assert fixed_dedent(code) == (
            'mo.md(f"""\n'
            "# Title\n\n"
            'Value: {f"{x:.2f}"}\n\n'
            "    indented_code_block()\n"
            '""")'
        )

    def test_no_spurious_trailing_newline(self):
        # A trailing newline must not survive into the result (it would add a
        # spurious blank line before the auto-generated `return` on save).
        assert fixed_dedent("    import x\n") == "import x"
        assert fixed_dedent("    x = 1\n    y = 2\n") == "x = 1\ny = 2"

    def test_unindent_mismatch_falls_back(self):
        # tokenize raises IndentationError for a dedent to an unestablished
        # level (issue #10415). The mismatched line keeps its offset from the
        # base indent.
        code = (
            "\n    def apply_adjustments():\n        value = 1\n"
            "        return value\n\n     apply_adjustments():\n    "
        )
        assert fixed_dedent(code) == (
            "\ndef apply_adjustments():\n    value = 1\n"
            "    return value\n\n apply_adjustments():\n"
        )


def test_fixed_dedent_reuses_tokenization():
    target = "marimo._ast.dedent.tokenize.generate_tokens"
    with assert_call_counts({target: 0}):
        assert fixed_dedent("x = 1\n\ny = 2\n") == "x = 1\n\ny = 2"
    with assert_call_counts({target: 1}):
        assert fixed_dedent('    x = """a\nb\n"""\n\n    y = 2') == (
            'x = """a\nb\n"""\n\ny = 2'
        )


def test_fixed_dedent_invalid_source_whitespace():
    # Tokenization of invalid strings differs across Python versions.
    assert fixed_dedent('x = "unterminated\n  \n') == smart_dedent(
        'x = "unterminated\n  '
    )
    assert fixed_dedent("x = (\n  \n") == "x = (\n"
    assert fixed_dedent("    x = 1\r    y = 2\r") == "x = 1\ny = 2"


def test_parse_notebook_preserves_nested_fstring_indentation():
    nb = (
        "import marimo\n\n"
        '__generated_with = "0.26.1"\n'
        "app = marimo.App()\n\n\n"
        "@app.cell\n"
        "def _(mo, x):\n"
        '    mo.md(f"""\n'
        "# Title\n\n"
        "Value: {f'{x:.2f}'}\n\n"
        "    indented_code_block()\n"
        '""")\n'
        "    return\n\n\n"
        'if __name__ == "__main__":\n'
        "    app.run()\n"
    )
    ir = parse_notebook(nb)
    assert ir.cells[0].code == (
        'mo.md(f"""\n'
        "# Title\n\n"
        "Value: {f'{x:.2f}'}\n\n"
        "    indented_code_block()\n"
        '""")'
    )


def test_setup_cell_with_nested_multiline_fstring():
    app = App()

    with app.setup:
        x = 3.14159
        template = f"""
header
{f"{x:.2f}"}
    indented
"""

    @app.cell
    def _():
        result = template
        return (result,)

    _, defs = app.run()
    assert defs["result"] == "\nheader\n3.14\n    indented\n"
