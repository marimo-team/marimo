from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from inline_snapshot import snapshot

from marimo._output.md import _md, latex
from tests.mocks import normalize_html_entities


def test_md() -> None:
    # Test basic markdown conversion
    input_text = "This is **bold** and this is _italic_."
    expected_output = '<span class="markdown prose dark:prose-invert contents"><span class="paragraph">This is <strong>bold</strong> and this is <em>italic</em>.</span></span>'
    assert _md(input_text).text == expected_output

    # Test disabling markdown class
    expected_output_no_class = '<span class="paragraph">This is <strong>bold</strong> and this is <em>italic</em>.</span>'
    assert (
        _md(input_text, apply_markdown_class=False).text
        == expected_output_no_class
    )


# def test_md_size() -> None:
#     input_text = "This is **bold** and this is _italic_."
#     expected_output = '<span class="markdown prose dark:prose-invert contents prose-lg"><span class="paragraph">This is <strong>bold</strong> and this is <em>italic</em>.</span></span>'
#     assert _md(input_text, size="lg").text == expected_output


def test_md_code_blocks() -> None:
    # Test code block conversion
    code_input = "```python\nprint('Hello, world!')\n```"
    expected_output = '<div class="language-python codehilite"><pre><span></span><code><span class="nb">print</span><span class="p">(</span><span class="s1">&#39;Hello, world!&#39;</span><span class="p">)</span>\n</code></pre></div>'
    result = _md(code_input, apply_markdown_class=False).text
    assert normalize_html_entities(result) == normalize_html_entities(
        expected_output
    )


def test_md_latex() -> None:
    # Test inline LaTeX
    inline_latex = "Here is an inline equation $||(E=mc^2||)$"
    expected_inline = '<span class="paragraph">Here is an inline equation <marimo-tex class="arithmatex">||(||(E=mc^2||)||)</marimo-tex></span>'
    assert (
        _md(inline_latex, apply_markdown_class=False).text == expected_inline
    )

    # Test display LaTeX
    display_latex = "Here is a display equation:\n\n||[\nE = mc^2\n||]"
    expected_display = '<span class="paragraph">Here is a display equation:</span>\n<span class="paragraph">||[\nE = mc^2\n||]</span>'
    assert (
        _md(display_latex, apply_markdown_class=False).text == expected_display
    )

    # Test multiple LaTeX expressions
    multiple_latex = (
        "Equation 1: ||(a^2 + b^2 = c^2||) and equation 2: ||(E=mc^2||)"
    )
    expected_multiple = '<span class="paragraph">Equation 1: ||(a^2 + b^2 = c^2||) and equation 2: ||(E=mc^2||)</span>'
    assert (
        _md(multiple_latex, apply_markdown_class=False).text
        == expected_multiple
    )

    # Test LaTeX with markdown formatting
    mixed_latex = "**Bold** ||(x^2||) and _italic_ ||[y = mx + b||]"
    expected_mixed = '<span class="paragraph"><strong>Bold</strong> ||(x^2||) and <em>italic</em> ||[y = mx + b||]</span>'
    assert _md(mixed_latex, apply_markdown_class=False).text == expected_mixed


def test_md_links() -> None:
    # Test external link conversion
    link_input = "[Google](https://google.com)"
    expected_output = '<span class="paragraph"><a href="https://google.com" rel="noopener noreferrer" target="_blank">Google</a></span>'
    assert _md(link_input, apply_markdown_class=False).text == (
        expected_output
    )


def test_md_footnotes() -> None:
    # Test footnote conversion. The footnote extension assigns a unique
    # prefix on each render (so multi-document pages don't collide), so
    # match the structure rather than the exact prefix.
    footnote_input = (
        "Here is a footnote reference[^1].\n\n[^1]: Here is the footnote."
    )
    rendered = _md(footnote_input, apply_markdown_class=False).text
    match = re.search(
        r'<span class="paragraph">Here is a footnote reference'
        r'<sup id="fnref:(\d+-1)"><a class="footnote-ref" '
        r'href="#fn:\1">1</a></sup>\.</span>\n'
        r'<div class="footnote">\n<hr />\n<ol>\n'
        r'<li id="fn:\1">Here is the footnote\.&#160;'
        r'<a class="footnote-backref" href="#fnref:\1" '
        r'title="Jump back to footnote 1 in the text">&#8617;</a></li>\n'
        r"</ol>\n</div>",
        rendered,
    )
    assert match is not None, rendered


def test_md_iconify() -> None:
    # Test iconify conversion
    iconify_input = "This is an icon: ::lucide:user::"
    expected_output = '<span class="paragraph">This is an icon: <iconify-icon icon="lucide:user" inline=""></iconify-icon></span>'
    assert (
        _md(iconify_input, apply_markdown_class=False).text == expected_output
    )

    # Test multiple icons
    multiple_icons_input = "Icons: ::mdi:home:: ::fa:car:: ::lucide:settings::"
    expected_output = '<span class="paragraph">Icons: <iconify-icon icon="mdi:home" inline=""></iconify-icon> <iconify-icon icon="fa:car" inline=""></iconify-icon> <iconify-icon icon="lucide:settings" inline=""></iconify-icon></span>'
    assert (
        _md(multiple_icons_input, apply_markdown_class=False).text
        == expected_output
    )

    # Test icon within other markdown elements
    mixed_input = "# Header with ::lucide:star:: icon\n\n**Bold text with ::mdi:alert:: icon**"
    expected_output = '<h1 id="header-with-icon">Header with <iconify-icon icon="lucide:star" inline=""></iconify-icon> icon</h1>\n<span class="paragraph"><strong>Bold text with <iconify-icon icon="mdi:alert" inline=""></iconify-icon> icon</strong></span>'
    assert _md(mixed_input, apply_markdown_class=False).text == expected_output


def test_md_sane_lists() -> None:
    input_text = "2. hey\n3. hey"
    expected_output = '<ol start="2">\n<li>hey</li>\n<li>hey</li>\n</ol>'
    assert _md(input_text, apply_markdown_class=False).text == expected_output


def test_md_breakless_lists() -> None:
    # Test that breakless lists removes <p> tags from within <li> elements
    # for more compact list formatting
    input_text = """- Item 1

- Item 2

- Item 3"""

    result = _md(input_text, apply_markdown_class=False).text

    assert result == snapshot(
        """\
<ul>
<li>Item 1</li>
<li>Item 2</li>
<li>Item 3</li>
</ul>\
"""
    )

    # Ensure no <p> tags are present in list items
    assert "<li><p>" not in result
    assert "</p></li>" not in result


@pytest.mark.parametrize("spaces", [2, 4])
def test_md_flexible_indent_spaces(spaces: int) -> None:
    indent = " " * spaces
    input_text = f"""- Item 1
{indent}- Nested item
{indent}{indent}- Deep nested
- Item 2"""

    result = _md(input_text, apply_markdown_class=False).text

    # Should create properly nested lists with 2-space or 4-space indentation
    assert result == snapshot(
        """\
<ul>
<li>Item 1<ul>
<li>Nested item<ul>
<li>Deep nested</li>
</ul>
</li>
</ul>
</li>
<li>Item 2</li>
</ul>\
"""
    )


def test_md_flexible_indent_mixed_normalization() -> None:
    # Test that inconsistent indentation gets normalized
    input_text = """- Item 1
   - Nested item (3 spaces, should normalize to 2 or 4)
      - Deep nested (6 spaces)
- Item 2"""

    result = _md(input_text, apply_markdown_class=False).text

    # Should normalize inconsistent spacing and still create valid lists
    assert result == snapshot(
        """\
<ul>
<li>Item 1<ul>
<li>Nested item (3 spaces, should normalize to 2 or 4)<ul>
<li>Deep nested (6 spaces)</li>
</ul>
</li>
</ul>
</li>
<li>Item 2</li>
</ul>\
"""
    )


@pytest.mark.parametrize("spaces", [2, 4])
def test_md_flexible_indent_ordered_lists(spaces: int) -> None:
    indent = " " * spaces
    input_text = f"""1. Item 1
{indent}1. Nested ordered item
{indent}{indent}1. Deep nested ordered
2. Item 2"""

    result = _md(input_text, apply_markdown_class=False).text

    # Should create properly nested ordered lists
    assert result == snapshot(
        """\
<ol>
<li>Item 1<ol>
<li>Nested ordered item<ol>
<li>Deep nested ordered</li>
</ol>
</li>
</ol>
</li>
<li>Item 2</li>
</ol>\
"""
    )


def test_md_nested_list_no_paragraph_wrapper() -> None:
    # Nested list items should not have <p>/<span class="paragraph"> wrappers
    input_text = """- Item 1
  - Nested item
- Item 2"""

    result = _md(input_text, apply_markdown_class=False).text
    assert result == snapshot(
        """\
<ul>
<li>Item 1<ul>
<li>Nested item</li>
</ul>
</li>
<li>Item 2</li>
</ul>\
"""
    )
    assert '<span class="paragraph">' not in result


def test_md_nested_list_preserves_multi_paragraph() -> None:
    input_text = """- Paragraph one

    Paragraph two

- Item 2"""

    result = _md(input_text, apply_markdown_class=False).text
    assert result == snapshot(
        """\
<ul>
<li>
<span class="paragraph">Paragraph one</span>
<span class="paragraph">Paragraph two</span>
</li>
<li>Item 2</li>
</ul>\
"""
    )


def test_md_admonition_paragraph_tags_balanced() -> None:
    # Regression for https://github.com/marimo-team/marimo/issues/9847
    input_text = """/// error
Nope!
///"""

    result = _md(input_text, apply_markdown_class=False).text
    assert result == snapshot(
        """\
<div class="admonition error">
<span class="admonition-title">Error</span>
<span class="paragraph">Nope!</span>
</div>\
"""
    )
    assert '<p class="admonition-title"' not in result
    assert "<p>" not in result
    assert "</p>" not in result


@pytest.mark.parametrize(
    "kind", ["note", "warning", "danger", "tip", "error", "caution"]
)
def test_md_admonition_well_formed(kind: str) -> None:
    result = _md(f"/// {kind}\nBody text\n///").text
    assert f'<div class="admonition {kind}">' in result
    assert '<span class="admonition-title">' in result
    assert '<span class="paragraph">Body text</span>' in result
    assert "<p>" not in result
    assert "</p>" not in result


def test_md_admonition_custom_title_well_formed() -> None:
    result = _md("/// note | My Title\nbody here\n///").text
    assert '<span class="admonition-title">My Title</span>' in result
    assert "<p>" not in result
    assert "</p>" not in result


def test_md_nested_list_with_inline_elements() -> None:
    # Inline elements like bold/italic/code should survive p-unwrapping
    input_text = """- **Bold item**
    - *Nested italic*
        - `code item`"""

    result = _md(input_text, apply_markdown_class=False).text
    assert result == snapshot(
        """\
<ul>
<li><strong>Bold item</strong></li>
<li><em>Nested italic</em><ul>
<li><code>code item</code></li>
</ul>
</li>
</ul>\
"""
    )


def test_md_nested_mixed_list_types() -> None:
    # Mixed ordered/unordered nested lists should unwrap correctly
    input_text = """1. Ordered item
  - Unordered nested
  - Another nested
2. Second ordered"""

    result = _md(input_text, apply_markdown_class=False).text
    assert result == snapshot(
        """\
<ol>
<li>Ordered item<ul>
<li>Unordered nested</li>
<li>Another nested</li>
</ul>
</li>
<li>Second ordered</li>
</ol>\
"""
    )


def test_md_breakless_lists_with_paragraphs() -> None:
    # Test CommonMark-style list interruption
    input_text_no_blank = """This is GitHub-flavored markdown:
- Item 1
- Item 2
- Item 3"""
    result = _md(input_text_no_blank, apply_markdown_class=False).text
    assert result == snapshot(
        """\
<span class="paragraph">This is GitHub-flavored markdown:</span>
<ul>
<li>Item 1</li>
<li>Item 2</li>
<li>Item 3</li>
</ul>\
"""
    )

    # Test 2: With blank line (should work the same)
    input_text_with_blank = """This is GitHub-flavored markdown:

- Item 1
- Item 2
- Item 3"""
    next_result = _md(input_text_with_blank, apply_markdown_class=False).text
    # Same as previous result
    assert result == next_result


def test_md_commonmark_examples() -> None:
    # Test the exact CommonMark spec example (Example 283)
    commonmark_input = """Foo
- bar
- baz"""
    result = _md(commonmark_input, apply_markdown_class=False).text
    assert result == snapshot(
        """\
<span class="paragraph">Foo</span>
<ul>
<li>bar</li>
<li>baz</li>
</ul>\
"""
    )

    # Test with ordered lists too
    ordered_input = """Text here
1. First item
2. Second item"""
    result = _md(ordered_input, apply_markdown_class=False).text
    assert result == snapshot(
        """\
<span class="paragraph">Text here</span>
<ol>
<li>First item</li>
<li>Second item</li>
</ol>\
"""
    )


def test_md_pycon_detection() -> None:
    # Test basic pycon detection with >>> prompts
    pycon_input = """```
>>> print("Hello, world!")
Hello, world!
>>> x = 42
>>> print(x)
42
```"""
    result = _md(pycon_input, apply_markdown_class=False).text
    assert "language-pycon" in result
    assert "&gt;&gt;&gt;" in result  # HTML-encoded >>>

    # Test pycon detection with continuation prompts
    pycon_continuation = """```
>>> def hello():
...     print("Hello")
...     return True
>>> hello()
Hello
True
```"""
    result = _md(pycon_continuation, apply_markdown_class=False).text
    assert "language-pycon" in result
    assert "&gt;&gt;&gt;" in result  # HTML-encoded >>>

    # Test mixed prompts
    mixed_prompts = """```
>>> import os
>>> for i in range(2):
...     print(i)
0
1
>>> print("done")
done
```"""
    result = _md(mixed_prompts, apply_markdown_class=False).text
    assert "language-pycon" in result

    # Test that regular python code is not converted
    regular_python = """```python
def hello():
    print("Hello")
    return True

hello()
```"""
    result = _md(regular_python, apply_markdown_class=False).text
    assert "language-python" in result
    assert "language-pycon" not in result

    # Test that code without language is converted if it has pycon patterns
    no_language_pycon = """```
>>> 1 + 1
2
>>> "hello".upper()
'HELLO'
```"""
    result = _md(no_language_pycon, apply_markdown_class=False).text
    assert "language-pycon" in result

    # Test that code without prompts is not converted
    no_prompts = """```
print("Hello")
x = 42
print(x)
```"""
    result = _md(no_prompts, apply_markdown_class=False).text
    assert "language-pycon" not in result

    # Test edge case: low ratio of prompts (should not convert)
    low_ratio = """```
>>> print("one line with prompt")
line without prompt
another line without prompt
yet another line without prompt
and another line without prompt
```"""
    result = _md(low_ratio, apply_markdown_class=False).text
    # Should not be converted because prompt ratio is too low (1/5 = 20% < 30%)
    assert "language-pycon" not in result

    # Test edge case: high ratio of prompts (should convert)
    high_ratio = """```
>>> print("first")
first
>>> print("second")
second
>>> print("third")
third
some output
```"""
    result = _md(high_ratio, apply_markdown_class=False).text
    # Should be converted because prompt ratio is high (3/7 = ~43% > 30%)
    assert "language-pycon" in result

    # Test empty code block
    empty_block = """```
```"""
    result = _md(empty_block, apply_markdown_class=False).text
    assert "language-pycon" not in result

    # Test with specified language other than python (should not convert)
    other_language = """```javascript
>>> this is not python
console.log("hello");
```"""
    result = _md(other_language, apply_markdown_class=False).text
    assert "language-javascript" in result
    assert "language-pycon" not in result

    # Test with whitespace around prompts
    whitespace_prompts = """```
   >>> print("with spaces")
   with spaces
   >>> x = 1
```"""
    result = _md(whitespace_prompts, apply_markdown_class=False).text
    assert "language-pycon" in result

    # Test single line with prompt (should convert)
    single_line = """```
>>> print("single")
```"""
    result = _md(single_line, apply_markdown_class=False).text
    assert "language-pycon" in result

    # Test only continuation prompts (should convert)
    only_continuation = """```
... print("continuation")
... print("more")
```"""
    result = _md(only_continuation, apply_markdown_class=False).text
    assert "language-pycon" in result


def test_md_repr_markdown():
    input_text = "This is **bold** and this is _italic_."
    md = _md(input_text)
    assert md._repr_markdown_() == input_text


def test_md_format():
    input_text = "This is **bold** and this is _italic_."
    md = _md(input_text)
    assert f"{md}" == input_text

    input_text = "```python\nprint('Hello, world!')\n```"
    md = _md(input_text)
    assert f"{md}" == input_text


def test_md_mime_type():
    # Test that _md returns text/markdown mime type for proper sanitization
    input_text = "This is **bold** and this is _italic_."
    md = _md(input_text)
    mime_type, content = md._mime_()
    # Has markdown mime type so the frontend knows to sanitize it
    assert mime_type == "text/markdown"
    # Content should be the rendered HTML
    assert "<strong>bold</strong>" in content
    assert "<em>italic</em>" in content


def test_md_mime_type_with_script():
    # Test that _md returns text/markdown even with potentially dangerous content
    # The frontend will sanitize it
    input_text = "# Title\n\nSome text"
    md = _md(input_text)
    # Has markdown mime type so the frontend knows to sanitize it
    mime_type, content = md._mime_()
    assert mime_type == "text/markdown"
    assert "Title" in content


def test_md_caret_superscript() -> None:
    # Test superscript conversion
    superscript_input = "H^2^O"
    expected_output = '<span class="paragraph">H<sup>2</sup>O</span>'
    assert (
        _md(superscript_input, apply_markdown_class=False).text
        == expected_output
    )

    # Test superscript with spaces
    superscript_spaces = "text^a\\ superscript^"
    expected_spaces = (
        '<span class="paragraph">text<sup>a superscript</sup></span>'
    )
    assert (
        _md(superscript_spaces, apply_markdown_class=False).text
        == expected_spaces
    )


def test_md_caret_insert() -> None:
    # Test insert (underline) conversion
    insert_input = "^^Insert me^^"
    expected_output = '<span class="paragraph"><ins>Insert me</ins></span>'
    assert (
        _md(insert_input, apply_markdown_class=False).text == expected_output
    )

    # Test insert with markdown formatting
    insert_bold = "This is ^^important^^ text"
    expected_bold = (
        '<span class="paragraph">This is <ins>important</ins> text</span>'
    )
    assert _md(insert_bold, apply_markdown_class=False).text == expected_bold


def test_md_caret_combined() -> None:
    # Test caret combined with tilde (subscript/strikethrough)
    combined_input = "CH~3~CH~2~OH with H^2^O"
    expected_output = '<span class="paragraph">CH<sub>3</sub>CH<sub>2</sub>OH with H<sup>2</sup>O</span>'
    assert (
        _md(combined_input, apply_markdown_class=False).text == expected_output
    )


@patch("marimo._runtime.output")
def test_latex_via_path(output: MagicMock, tmp_path: Path) -> None:
    filename = tmp_path / "macros.tex"
    filename.write_text("\\newcommand{\\\\foo}{bar}")
    latex(filename=filename)
    assert (
        output.append.call_args[0][0].text
        == '<span class="markdown prose dark:prose-invert contents"><marimo-tex class="arithmatex">||[\n\\newcommand{\\\\foo}{bar}\n||]</marimo-tex></span>'
    )


@patch("marimo._runtime.output")
@patch("marimo._output.md.urlopen")
def test_latex_via_url(mock_urlopen: MagicMock, output: MagicMock) -> None:
    mock_response = MagicMock()
    mock_response.read.return_value = b"\\newcommand{\\\\foo}{bar}"
    mock_urlopen.return_value.__enter__.return_value = mock_response

    latex(filename="https://example.com/macros.tex")
    assert (
        output.append.call_args[0][0].text
        == '<span class="markdown prose dark:prose-invert contents"><marimo-tex class="arithmatex">||[\n\\newcommand{\\\\foo}{bar}\n||]</marimo-tex></span>'
    )


@patch("marimo._runtime.output")
def test_latex_via_text(output: MagicMock) -> None:
    latex("\\newcommand{\\\\foo}{bar}")
    assert (
        output.append.call_args[0][0].text
        == '<span class="markdown prose dark:prose-invert contents"><marimo-tex class="arithmatex">||[\n\\newcommand{\\\\foo}{bar}\n||]</marimo-tex></span>'
    )


@patch("marimo._runtime.output")
def test_latex_via_text_keyword(output: MagicMock) -> None:
    latex(text="\\newcommand{\\\\foo}{bar}")
    assert (
        output.append.call_args[0][0].text
        == '<span class="markdown prose dark:prose-invert contents"><marimo-tex class="arithmatex">||[\n\\newcommand{\\\\foo}{bar}\n||]</marimo-tex></span>'
    )


def test_latex_both_args_raises(tmp_path: Path) -> None:
    filename = tmp_path / "macros.tex"
    filename.write_text("\\newcommand{\\\\foo}{bar}")
    with pytest.raises(
        ValueError, match=r"Cannot provide both 'text' and 'filename'\."
    ):
        latex("\\newcommand{\\\\foo}{bar}", filename=filename)

    with pytest.raises(
        ValueError, match=r"Cannot provide both 'text' and 'filename'\."
    ):
        latex(text="\\newcommand{\\\\foo}{bar}", filename=filename)


def test_latex_neither_arg_raises() -> None:
    with pytest.raises(
        ValueError, match=r"Must provide either 'text' or 'filename'\."
    ):
        latex()


def test_latex_invalid_filename_raises() -> None:
    with pytest.raises(
        ValueError, match=r"Invalid filename: nonexistent\.tex"
    ):
        latex(filename="nonexistent.tex")

    with pytest.raises(
        ValueError, match=r"Invalid filename: nonexistent\.tex"
    ):
        latex(filename=Path("nonexistent.tex"))


@patch("marimo._output.md.is_pyodide")
def test_b64_extension_not_in_non_wasm(mock_is_pyodide: MagicMock) -> None:
    # Test that b64 extension is NOT included in non-WASM mode
    from marimo._output.md import (
        _get_extension_configs,
        _get_extensions,
        _get_markdown,
    )

    mock_is_pyodide.return_value = False

    # Clear the cache to ensure fresh evaluation
    _get_extensions.cache_clear()
    _get_extension_configs.cache_clear()
    _get_markdown.cache_clear()

    extensions = _get_extensions()
    configs = _get_extension_configs()

    # b64 should not be in the extensions list
    assert "pymdownx.b64" not in extensions
    # b64 should not be in the config
    assert "pymdownx.b64" not in configs


@patch("marimo._runtime.runtime.notebook_dir")
@patch("marimo._output.md.is_pyodide")
def test_b64_extension_in_wasm(
    mock_is_pyodide: MagicMock, mock_notebook_dir: MagicMock
) -> None:
    # Test that b64 extension IS included in WASM mode
    from marimo._output.md import (
        _get_extension_configs,
        _get_extensions,
        _get_markdown,
    )

    mock_is_pyodide.return_value = True
    mock_notebook_dir.return_value = "/fake/notebook/dir"

    # Clear the cache to ensure fresh evaluation
    _get_extensions.cache_clear()
    _get_extension_configs.cache_clear()
    _get_markdown.cache_clear()

    extensions = _get_extensions()
    configs = _get_extension_configs()

    # b64 should be in the extensions list
    assert "pymdownx.b64" in extensions
    # b64 should be in the config with the correct base_path
    assert "pymdownx.b64" in configs
    assert configs["pymdownx.b64"]["base_path"] == "/fake/notebook/dir"


@patch("marimo._runtime.runtime.notebook_dir")
@patch("marimo._output.md.is_pyodide")
def test_md_with_b64_in_wasm(
    mock_is_pyodide: MagicMock,
    mock_notebook_dir: MagicMock,
    tmp_path: Path,
) -> None:
    # Test that markdown with image paths gets base64 encoded in WASM mode
    from marimo._output.md import (
        _get_extension_configs,
        _get_extensions,
        _get_markdown,
    )

    mock_is_pyodide.return_value = True
    mock_notebook_dir.return_value = str(tmp_path)

    # Create a small test image (1x1 transparent PNG)
    image_path = tmp_path / "test.png"
    # This is a minimal valid 1x1 transparent PNG
    png_data = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00"
        b"\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx"
        b"\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    image_path.write_bytes(png_data)

    # Clear the cache to ensure fresh evaluation
    _get_extensions.cache_clear()
    _get_extension_configs.cache_clear()
    _get_markdown.cache_clear()

    # Test markdown with image reference using b64 syntax
    # The pymdownx.b64 extension uses ![](test.png) syntax and converts to base64
    md_input = "![alt text](test.png)"
    result = _md(md_input, apply_markdown_class=False).text

    # In WASM mode with b64 extension, the image should be base64 encoded
    assert "data:image/png;base64," in result
    assert "alt text" in result


def test_md_indented_code_blocks() -> None:
    # Test that indented code blocks (4 spaces) are properly recognized
    # This requires disable_indented_code_blocks=False in pymdownx.superfences
    indented_code_input = """This is some text

    def foo():
        return "bar"

And more text"""

    result = _md(indented_code_input, apply_markdown_class=False).text

    # Should contain a code block with proper syntax highlighting
    assert "<code>" in result
    assert "def" in result
    assert "foo" in result

    # Verify it's wrapped in proper code block structure
    assert "codehilite" in result or "<pre>" in result

    # Test that the text before and after is preserved
    assert "This is some text" in result
    assert "And more text" in result


def test_md_display_math_without_blank_lines() -> None:
    # Single-line $$...$$ without blank lines should render as display math
    result = _md("Hello\n$$f(x)$$\nworld", apply_markdown_class=False).text
    assert "||[" in result  # block delimiters
    assert "||(" not in result  # NOT inline delimiters
    assert "marimo-tex" in result

    # Same with blank lines (regression check) — should produce same output
    result_with_blanks = _md(
        "Hello\n\n$$f(x)$$\n\nworld", apply_markdown_class=False
    ).text
    assert result == result_with_blanks

    # Multi-line $$...$$ without blank lines
    result_multi = _md(
        "Hello\n$$\nf(x)\n$$\nworld", apply_markdown_class=False
    ).text
    assert "||[" in result_multi
    assert "||(" not in result_multi
    assert "marimo-tex" in result_multi

    # Multiple $$ blocks without blank lines
    result_multiple = _md("$$a$$\n$$b$$", apply_markdown_class=False).text
    assert result_multiple.count("||[") == 2
    assert "||(" not in result_multiple

    # $$ at start of text
    result_start = _md("$$f(x)$$\nworld", apply_markdown_class=False).text
    assert "||[" in result_start
    assert "||(" not in result_start

    # $$ at end of text
    result_end = _md("Hello\n$$f(x)$$", apply_markdown_class=False).text
    assert "||[" in result_end
    assert "||(" not in result_end

    # Inline $...$ should NOT be affected
    result_inline = _md("Hello $f(x)$ world", apply_markdown_class=False).text
    assert "||(" in result_inline  # inline delimiters
    assert "||[" not in result_inline  # NOT block delimiters

    # $$ inside code blocks should NOT be affected
    result_code = _md(
        "```\na = 1\n$$ not math\n```", apply_markdown_class=False
    ).text
    assert "marimo-tex" not in result_code
    assert "$$ not math" in result_code


@pytest.mark.parametrize(
    "equation",
    [
        "$$\ny = a\n+ b\n- c\n$$",
        "\\[\ny = a\n+ b\n- c\n\\]",
        ".. math::\n\n    y = a\n    + b\n    - c",
    ],
)
def test_md_display_math_before_list(equation: str) -> None:
    text = f"{equation}\n- First\n- Second"
    assert _md(text, apply_markdown_class=False).text == snapshot(
        '<marimo-tex class="arithmatex">||[\ny = a\n+ b\n- c\n||]</marimo-tex>'
        "<ul>\n<li>First</li>\n<li>Second</li>\n</ul>"
    )


def test_md_list_markers_in_latex_environment() -> None:
    text = "\\begin{align*}\ny &= a\n+ b\n\\end{align*}"
    assert _md(text, apply_markdown_class=False).text == snapshot(
        '<marimo-tex class="arithmatex">||[\\begin{align*}\ny &amp;= a\n+ b\n\\end{align*}||]</marimo-tex>'
    )


def test_md_display_math_as_list_item() -> None:
    text = "- $$a\n  + b$$\n  - Nested\n- Next"
    assert _md(text, apply_markdown_class=False).text == snapshot(
        "<ul>\n"
        '<li><marimo-tex class="arithmatex">||[a\n  + b||]</marimo-tex><ul>\n'
        "<li>Nested</li>\n</ul>\n</li>\n<li>Next</li>\n</ul>"
    )


def test_md_display_math_as_nested_list_item() -> None:
    text = "- Parent\n  - $$a\n    + b$$\n  - Sibling\n- Next"
    assert _md(text, apply_markdown_class=False).text == snapshot(
        "<ul>\n<li>Parent<ul>\n"
        '<li><marimo-tex class="arithmatex">||[a\n+ b||]</marimo-tex></li>\n'
        "<li>Sibling</li>\n</ul>\n</li>\n<li>Next</li>\n</ul>"
    )


@pytest.mark.parametrize(
    "text",
    [
        "- $$x$$\n  Tail",
        "1. \\[x\\]\n   Tail",
        "- Item\n  More\n  $$x$$\n  Tail",
    ],
)
def test_md_display_math_list_item_with_continuation(text: str) -> None:
    root = ET.fromstring(_md(text).text)
    (item,) = root.findall("*/li")
    assert [(node.tag, node.text) for node in item[-2:]] == [
        ("marimo-tex", "||[x||]"),
        ("span", "Tail"),
    ]


def test_md_display_math_list_item_before_prose() -> None:
    text = "- $$a\n  + b$$\nEnd"
    assert _md(text, apply_markdown_class=False).text == snapshot(
        '<ul>\n<li><marimo-tex class="arithmatex">||[a\n  + b||]</marimo-tex></li>\n</ul>\n'
        '<span class="paragraph">End</span>'
    )


@pytest.mark.parametrize("indent", [1, 2, 3])
def test_md_indented_top_level_math_list(indent: int) -> None:
    pad = " " * indent
    text = f"Intro\n{pad}- $$a\n{pad}  + b$$\n{pad}- Next\n\nEnd"
    assert _md(text, apply_markdown_class=False).text == snapshot(
        '<span class="paragraph">Intro</span>\n<ul>\n'
        '<li><marimo-tex class="arithmatex">||[a\n  + b||]</marimo-tex></li>\n'
        '<li>Next</li>\n</ul>\n<span class="paragraph">End</span>'
    )


def test_md_unclosed_display_math_preserves_list() -> None:
    text = "$$unfinished\n+ First\n+ Second\n$$x$$"
    assert _md(text, apply_markdown_class=False).text == snapshot(
        '<span class="paragraph">$$unfinished</span>\n'
        "<ul>\n<li>First</li>\n<li>Second</li>\n</ul>\n"
        '<marimo-tex class="arithmatex">||[x||]</marimo-tex>'
    )


def test_md_math_delimiter_inside_multiline_code_span() -> None:
    text = "`example\n$$ literal\nend`\n- First\n- Second\n$$\nx\n+ b\n$$"
    assert _md(text, apply_markdown_class=False).text == snapshot(
        '<span class="paragraph"><code>example\n$$ literal\nend</code></span>\n'
        "<ul>\n<li>First</li>\n<li>Second</li>\n</ul>\n"
        '<marimo-tex class="arithmatex">||[\nx\n+ b\n||]</marimo-tex>'
    )


def test_md_unmatched_backticks_before_code_span() -> None:
    # Python-Markdown can pair a longer opener with a shorter closer.
    assert "marimo-tex" not in _md(r"Text ``unfinished `\[x\]`").text
    assert r"<code>\[x\]</code>" in _md(r"Text `unfinished ``\[x\]``").text
    assert r"<code>\[x\]</code>" in _md("Text ``unfinished\n\n`\\[x\\]`").text


def test_md_display_math_in_footnote() -> None:
    text = (
        "Reference[^1]\n\n[^1]: Note\n    $$x$$\n    Tail\n\n        $$code$$"
    )
    result = _md(text, apply_markdown_class=False).text
    assert (
        '<span class="paragraph">Note</span>\n'
        '<marimo-tex class="arithmatex">||[x||]</marimo-tex>'
        '<span class="paragraph">Tail</span>'
    ) in result
    assert "<code>$$code$$\n</code>" in re.sub(r"</?span[^>]*>", "", result)


def test_md_list_markers_in_fenced_code() -> None:
    text = "~~~text\n$$a\n+ b$$\n~~~"
    assert "<code>$$a\n+ b$$\n</code>" in _md(text).text


@pytest.mark.parametrize(
    "code",
    [
        "$$\na\n+ b\n$$",
        "- $$a\n  b$$",
        "before\n$$\na\n+ b\n$$\nafter",
        "\\[a\n+ b\\]",
    ],
)
def test_md_display_math_in_indented_code(code: str) -> None:
    text = "Example\n\n    " + code.replace("\n", "\n    ") + "\n\nEnd"
    result = _md(text, apply_markdown_class=False).text
    assert f"<code>{code}\n</code>" in re.sub(r"</?span[^>]*>", "", result)


@pytest.mark.parametrize(
    "text",
    [
        "Example\n  \\[x\\]\nEnd",
        "Example\n\\[\n\nx\n\\]\nEnd",
        "Use `code` \\[x\\]",
        "Use `code` - \\[x\\]",
        "\\[x\\] `code`",
    ],
)
def test_md_bracket_math_in_prose(text: str) -> None:
    result = _md(text, apply_markdown_class=False).text
    assert re.search(
        r'<marimo-tex class="arithmatex">\|\|\[\s*x\s*\|\|\]</marimo-tex>',
        result,
    )
    assert "$" not in result


def test_md_standalone_bracket_math_preserves_display_newlines() -> None:
    assert _md(r"\[x\]", apply_markdown_class=False).text == snapshot(
        '<marimo-tex class="arithmatex">||[\nx\n||]</marimo-tex>'
    )


def test_md_normalizes_rst_math_directives() -> None:
    result = _md(
        "For t > 0:\n\n.. math::\n\n    m_t = \\beta_1 \\cdot g_t",
        apply_markdown_class=False,
    ).text
    assert ".. math::" not in result
    assert "<marimo-tex" in result
    assert "||[" in result
    assert "m_t = \\beta_1 \\cdot g_t" in result


def test_md_normalizes_math_roles_and_latex_delimiters() -> None:
    result = _md(
        r"Inline :math:`x^2`, :math:<code>\alpha_t</code>, \(y^2\), and \[z^2\].",
        apply_markdown_class=False,
    ).text

    assert ":math:`" not in result
    assert ":math:<code>" not in result
    assert result.count("<marimo-tex") >= 4
    assert "||(x^2||)" in result
    assert "||(\\alpha_t||)" in result
    assert "||(y^2||)" in result
    assert "||[" in result
    assert "z^2" in result


def test_md_math_normalization_skips_fenced_and_inline_code() -> None:
    result = _md(
        "```\n:math:`x`\n.. math::\n```\n\nUse `:math:` as text and :math:`y`.",
        apply_markdown_class=False,
    ).text

    assert "codehilite" in result
    assert "<code>:math:</code>" in result
    assert ":math:`y`" not in result
    assert result.count("<marimo-tex") == 1
    assert "||(y||)" in result


@pytest.mark.parametrize(
    ("equation", "body"),
    [
        ("$$\n   y = a\n   - b\n   $$", "\ny = a\n- b\n"),
        ("$$y = a\n   - b$$", "y = a\n- b"),
        ("\\[\n   y = a\n   - b\n   \\]", "\ny = a\n- b\n"),
        ("\\[y = a\n   - b\\]", "y = a\n- b"),
    ],
)
def test_md_display_math_inside_list_item(equation: str, body: str) -> None:
    text = (
        "1. Item one.\n"
        "2. Item two with inline $a^2$ math, then a display block:\n"
        f"   {equation}\n"
        "   and continuing text.\n"
        "3. Item three.\n"
    )
    result = _md(text, apply_markdown_class=False).text

    assert result == (
        "<ol>\n"
        "<li>Item one.</li>\n"
        "<li>\n"
        '<span class="paragraph">Item two with inline <marimo-tex class="arithmatex">||(a^2||)</marimo-tex> math, then a display block:</span>\n'
        f'<marimo-tex class="arithmatex">||[{body}||]</marimo-tex>'
        '<span class="paragraph">and continuing text.</span>\n'
        "</li>\n"
        "<li>Item three.</li>\n"
        "</ol>"
    )


@pytest.mark.parametrize(
    "text",
    [
        "- Item\n  $$\n  a\n  + b\n  $$",
        "\n    - Item\n      $$\n      a\n      + b\n      $$\n    ",
    ],
)
def test_md_display_math_at_end_of_single_item_list(text: str) -> None:
    assert _md(text, apply_markdown_class=False).text == snapshot(
        '<ul>\n<li>\n<span class="paragraph">Item</span>\n'
        '<marimo-tex class="arithmatex">||[\na\n+ b\n||]</marimo-tex></li>\n</ul>'
    )


@pytest.mark.parametrize("indent", [2, 4])
@pytest.mark.parametrize(
    ("opening", "closing"),
    [("$$", "$$"), ("\\[", "\\]"), ("\\begin{align}", "\\end{align}")],
)
@pytest.mark.parametrize("operator", ["+b", "+ b"])
def test_md_math_stays_in_nested_item(
    indent: int, opening: str, closing: str, operator: str
) -> None:
    pad = " " * indent
    text = (
        f"- Parent\n{pad}- Child\n\n"
        f"{pad * 2}{opening}\n{pad * 2}a\n{pad * 2}{operator}\n{pad * 2}{closing}\n"
        f"{pad * 2}Tail\n{pad}- Sibling\n- Next"
    )
    body = f"\na\n{operator}\n"
    if opening.startswith("\\begin"):
        body = opening + body + closing
    root = ET.fromstring(_md(text, apply_markdown_class=False).text)
    parent, next_item = root.findall("li")
    assert parent.text == "Parent"
    assert next_item.text == "Next"
    child, sibling = parent.findall("ul/li")
    assert sibling.text == "Sibling"
    assert [(node.tag, node.text) for node in child] == [
        ("span", "Child"),
        ("marimo-tex", f"||[{body}||]"),
        ("span", "Tail"),
    ]


def test_md_display_math_paren_marker_not_treated_as_list() -> None:
    text = (
        "Some intro text.\n"
        "\n"
        "1) Not actually a list item, just prose ending in a number.\n"
        "   $$\n"
        "   E = mc^2\n"
        "   $$\n"
        "   trailing text.\n"
    )
    result = _md(text, apply_markdown_class=False).text
    assert "<pre>" not in result
    assert "codehilite" not in result
    assert "highlight" not in result


def test_md_display_math_list_item_with_blank_line_in_block() -> None:
    text = (
        "1. Item one.\n"
        "2. Item two with a multi-part display block:\n"
        "   $$\n"
        "   a = 1\n"
        "\n"
        "   b = 2\n"
        "   $$\n"
        "   trailing text.\n"
        "3. Item three.\n"
    )
    result = _md(text, apply_markdown_class=False).text
    assert result.count("<ol") == 1
    assert 'start="3"' not in result
    assert "Item three" in result
    assert "trailing text." in result


def test_md_display_math_deeper_indent_than_continuation() -> None:
    text = "- Item\n  continuation\n    $$x$$\n- Next\n"
    result = _md(text, apply_markdown_class=False).text
    assert result.count("<ul") == 1
    assert "||[x||]" in result
    assert "$$" not in result
    assert "Next" in result


@pytest.mark.parametrize(("first_indent", "second_indent"), [(2, 4), (4, 2)])
@pytest.mark.parametrize("multiline", [False, True])
def test_md_display_math_multiple_list_blocks(
    first_indent: int, second_indent: int, multiline: bool
) -> None:
    first_padding = " " * first_indent
    second_padding = " " * second_indent
    if multiline:
        first_math = f"{first_padding}$$\n{first_padding}x\n{first_padding}$$"
        second_math = (
            f"{second_padding}$$\n{second_padding}y\n{second_padding}$$"
        )
        rendered_x = "\nx\n"
        rendered_y = "\ny\n"
    else:
        first_math = f"{first_padding}$$x$$"
        second_math = f"{second_padding}$$y$$"
        rendered_x = "x"
        rendered_y = "y"
    text = (
        f"- Item\n  continuation\n{first_math}\n"
        f"  after\n{second_math}\n  end\n- Next"
    )
    assert _md(text, apply_markdown_class=False).text == (
        "<ul>\n<li>\n"
        '<span class="paragraph">Item\n  continuation</span>\n'
        f'<marimo-tex class="arithmatex">||[{rendered_x}||]</marimo-tex>'
        '<span class="paragraph">after</span>\n'
        f'<marimo-tex class="arithmatex">||[{rendered_y}||]</marimo-tex>'
        '<span class="paragraph">end</span>\n'
        "</li>\n<li>Next</li>\n</ul>"
    )


def test_md_list_continuation_without_math() -> None:
    text = "- Item\n  continuation\n- Next\n\n$$x$$"
    assert _md(text, apply_markdown_class=False).text == snapshot(
        "<ul>\n<li>Item\n  continuation</li>\n<li>Next</li>\n</ul>\n"
        '<marimo-tex class="arithmatex">||[x||]</marimo-tex>'
    )


@pytest.mark.parametrize("marker", ["-", "*", "+"])
def test_md_display_math_bullet_markers(marker: str) -> None:
    text = (
        f"{marker} Item one, no math here.\n"
        f"{marker} Item two with a display block:\n"
        "   $$\n"
        "   E = mc^2\n"
        "   $$\n"
        "   and continuing text.\n"
        f"{marker} Item three, plain.\n"
    )
    result = _md(text, apply_markdown_class=False).text
    assert result.count("<ul") == 1
    assert "||[" in result
    assert "$$" not in result
    assert "Item three, plain." in result
    assert "and continuing text." in result


@pytest.mark.parametrize("rule", ["- - -", "* * *", "- --", "* **"])
def test_md_display_math_after_horizontal_rule(rule: str) -> None:
    text = f"Intro\n\n{rule}\n  $$x$$\n  This should remain prose.\n\nEnd"
    assert _md(text, apply_markdown_class=False).text == snapshot(
        '<span class="paragraph">Intro</span>\n'
        "<hr />\n"
        '<marimo-tex class="arithmatex">||[x||]</marimo-tex>'
        '<span class="paragraph">This should remain prose.</span>\n'
        '<span class="paragraph">End</span>'
    )


def test_md_display_math_format_preserved() -> None:
    # __format__ should return original markdown text
    text = "Hello\n$$f(x)$$\nworld"
    md_obj = _md(text)
    assert f"{md_obj}" == text

    # _repr_markdown_ should return original markdown text
    assert md_obj._repr_markdown_() == text
