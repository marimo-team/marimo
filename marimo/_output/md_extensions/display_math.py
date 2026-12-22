# Copyright 2026 Marimo. All rights reserved.
from __future__ import annotations

import re
import textwrap
from functools import partial
from typing import TYPE_CHECKING

from markdown import Extension, Markdown, preprocessors  # type: ignore
from markdown.blockprocessors import BlockProcessor, HRProcessor  # type: ignore
from markdown.extensions.footnotes import FootnoteBlockProcessor  # type: ignore

if TYPE_CHECKING:
    from xml.etree.ElementTree import Element

# Python-Markdown accepts "1." markers, but not "1)".
LIST_MARKER_PATTERN = re.compile(r"^\s*([0-9]+\.|[-*+])\s+")


def starts_with_math_list(text: str) -> bool:
    """Check for display math on a list marker line or a continuation."""
    if not LIST_MARKER_PATTERN.match(text.partition("\n")[0]):
        return False
    return any(
        LIST_MARKER_PATTERN.sub("", line)
        .lstrip()
        .startswith(("$$", "\\[", "\\begin{", ".. math::"))
        for line in text.splitlines()
    )


def _reindent_equation(
    equation: str, source_indent: int, target_indent: int
) -> str:
    prefix = " " * source_indent
    body = "\n".join(
        line.removeprefix(prefix) for line in equation.split("\n")
    )
    return textwrap.indent(body, " " * target_indent)


class MathListItemProcessor(BlockProcessor):  # type: ignore[misc]
    """Keep the list parser from splitting an equation that starts an item."""

    def test(self, parent: Element, block: str) -> bool:
        if (
            "\n" not in block
            or "arithmatex-block" not in self.parser.blockprocessors
        ):
            return False
        marker = LIST_MARKER_PATTERN.match(block)
        if not marker:
            return False
        math = block[marker.end() :]
        if not any(
            LIST_MARKER_PATTERN.match(line) for line in math.split("\n")[1:]
        ):
            return False
        return bool(
            self.parser.blockprocessors["arithmatex-block"].test(parent, math)
        )

    def run(self, _parent: Element, blocks: list[str]) -> None:
        # Hide internal line breaks only after indented code has been excluded.
        blocks[0] = blocks[0].replace(
            "\n", self.parser.md.htmlStash.store("\n")
        )


class DisplayMathPreprocessor(preprocessors.Preprocessor):  # type: ignore[misc]
    """Group display equations before marimo adjusts list spacing and indentation.

    Arithmatex expects a separate Markdown block for each equation.
    Inside a list, the block must stay indented under its owning item.
    """

    DISPLAY_BLOCK = re.compile(
        r"(?:\$\$.+\$\$|\\\[.+\\\]|\\begin\{([a-z]+\*?)\}.+\\end\{\1\})\s*",
        re.DOTALL,
    )

    # Blocks with blank lines still need list indentation across paragraphs.
    DOLLAR_DOLLAR_PATTERN = re.compile(r"^\s*\$\$\s*$")

    TEX_ENVIRONMENT = re.compile(r"^\\begin\{([a-z]+\*?)\}")

    # Matches inline RST math role: :math:`...`
    INLINE_MATH_ROLE_PATTERN = re.compile(r"(?<!`):math:`([^`\n]+)`")
    # Matches role variant with embedded HTML code tag: :math:<code>...</code>
    INLINE_MATH_ROLE_HTML_CODE_PATTERN = re.compile(
        r":math:\s*<code>(.+?)</code>",
        re.DOTALL,
    )
    # Matches display bracket delimiters: \[...\]
    DISPLAY_BRACKET_PATTERN = re.compile(r"\\\[(.+?)\\\]", re.DOTALL)
    # Matches inline paren delimiters: \(...\)
    INLINE_PAREN_PATTERN = re.compile(r"\\\((.+?)\\\)", re.DOTALL)

    def run(self, lines: list[str]) -> list[str]:
        text = "\n".join(lines)
        if not self._contains_math_syntax(text):
            return lines

        blocks = self._group_display_math(self._normalize_math_syntax(text))
        return self._normalize_display_math_spacing(blocks)

    def _contains_math_syntax(self, text: str) -> bool:
        return (
            "$$" in text
            or "\\begin{" in text
            or ".. math::" in text
            or ":math:`" in text
            or ":math:<code>" in text
            or "\\(" in text
            or "\\[" in text
        )

    def _normalize_math_syntax(self, text: str) -> list[str]:
        r"""Convert supported math delimiters in non-inline-code regions.

        Supported conversions:
        - `:math:` inline roles and `:math:<code>` HTML variants -> `$...$`
        - `.. math::` blocks -> `$$...$$`
        - `\(...\)` -> `$...$`
        - Bracketed display math embedded in prose -> standalone blocks
        """
        lines = [""]
        segments = self._split_by_inline_code(text)
        for i, (segment, is_inline_code) in enumerate(segments):
            if is_inline_code:
                # A delimiter inside a code span cannot open a math block.
                lines[-1] += segment
                continue

            segment = self.INLINE_MATH_ROLE_PATTERN.sub(
                lambda match: f"${match.group(1).strip()}$",
                segment,
            )
            segment = self.INLINE_MATH_ROLE_HTML_CODE_PATTERN.sub(
                lambda match: f"${match.group(1).strip()}$",
                segment,
            )
            segment = self._convert_rst_math_blocks(segment)
            segment = self.DISPLAY_BRACKET_PATTERN.sub(
                partial(
                    self._to_display_math,
                    first=i == 0,
                    last=i == len(segments) - 1,
                ),
                segment,
            )
            segment = self.INLINE_PAREN_PATTERN.sub(
                lambda match: f"${match.group(1).strip()}$",
                segment,
            )
            first, *remaining = segment.split("\n")
            lines[-1] += first
            lines.extend(remaining)
        return lines

    def _group_display_math(self, lines: list[str]) -> list[str]:
        """Keep each complete equation together through list preprocessing."""
        result: list[str] = []
        start = 0
        closing: str | None = None
        for line in lines:
            result.append(line)
            stripped = line.strip()
            if not stripped or "\n" in line or stripped.count("$$") > 1:
                # Arithmatex cannot match across paragraphs or separate equations.
                closing = None
            elif closing and stripped.endswith(closing):
                result[start:] = ["\n".join(result[start:])]
                closing = None
            elif "$$" in stripped or (
                closing is None
                and ("\\begin{" in stripped or "\\[" in stripped)
            ):
                content = LIST_MARKER_PATTERN.sub("", stripped)
                start = len(result) - 1
                if content.startswith("$$"):
                    closing = "$$"
                elif content.startswith("\\[") and "\\]" not in content:
                    closing = "\\]"
                elif match := self.TEX_ENVIRONMENT.match(content):
                    end = rf"\end{{{match[1]}}}"
                    closing = None if end in content else end
                else:
                    closing = None
        return result

    def _normalize_display_math_spacing(self, lines: list[str]) -> list[str]:
        """Separate equations without moving them out of lists or footnotes."""
        result: list[str] = []
        continuation_indents: list[int] = []
        after_math = False
        for i, line in enumerate(lines):
            if not line.strip():
                result.append(line)
                continue

            indent = self._count_indent(line)
            while continuation_indents and indent < continuation_indents[-1]:
                continuation_indents.pop()
                after_math = False

            target = len(continuation_indents) * self.md.tab_length
            if indent >= target + self.md.tab_length:
                # An extra level of indentation is literal code.
                result.append(line)
                continue

            marker = LIST_MARKER_PATTERN.match(line)
            content = line[marker.end() :] if marker else line.lstrip()
            if marker and not HRProcessor.SEARCH_RE.fullmatch(line):
                # A top-level marker can have up to three leading spaces.
                # FlexibleIndent would otherwise turn it into indented code.
                if not continuation_indents and indent:
                    line = textwrap.dedent(line)
                continuation_indents.append(indent + 1)
                after_math = False
            elif FootnoteBlockProcessor.RE.match(line):
                continuation_indents.append(self.md.tab_length)
                after_math = False

            equation = self.DISPLAY_BLOCK.fullmatch(content) is not None
            if not marker:
                # Each container adds one Markdown tab to its content.
                if equation:
                    line = _reindent_equation(
                        line, source_indent=indent, target_indent=target
                    )
                elif continuation_indents and (
                    after_math or self.DOLLAR_DOLLAR_PATTERN.match(line)
                ):
                    line = textwrap.indent(line, " " * (target - indent))
                if equation and result and result[-1].strip():
                    result.append("")

            result.append(line)
            if equation:
                after_math = True
                if i + 1 < len(lines) and lines[i + 1].strip():
                    result.append("")
            elif self.DOLLAR_DOLLAR_PATTERN.match(line):
                after_math = True

        return result

    def _split_by_inline_code(self, text: str) -> list[tuple[str, bool]]:
        """Split text into inline-code and non-code segments.

        We skip normalization in inline code segments so examples such as
        ```:math:`x``` remain literal.
        """
        segments: list[tuple[str, bool]] = []
        last_run = {m[0]: m.start() for m in re.finditer(r"`+", text)}
        current: list[str] = []
        i = 0
        in_code = False
        delimiter = ""

        while i < len(text):
            char = text[i]
            if char == "`":
                # Keep ``:math:`...``` as a role token; its backticks are not
                # markdown inline-code delimiters.
                if not in_code and text[max(0, i - 6) : i] == ":math:":
                    role_end = text.find("`", i + 1)
                    if role_end != -1:
                        current.append(text[i : role_end + 1])
                        i = role_end + 1
                        continue

                j = i
                while j < len(text) and text[j] == "`":
                    j += 1
                ticks = text[i:j]

                if in_code and ticks == delimiter:
                    current.append(ticks)
                    segments.append(("".join(current), True))
                    current = []
                    in_code = False
                    delimiter = ""
                    i = j
                    continue

                # An unmatched run must not hide later spans of another length.
                if not in_code and i < last_run.get(ticks, i):
                    if current:
                        segments.append(("".join(current), False))
                        current = []
                    in_code = True
                    delimiter = ticks
                current.append(ticks)
                i = j
                continue

            current.append(char)
            i += 1

        if current:
            # Only a matching closing delimiter makes this a code span.
            segments.append(("".join(current), False))
        return segments

    def _convert_rst_math_blocks(self, text: str) -> str:
        """Convert `.. math::` directives to markdown display math blocks.

        Handles inline and multiline directive bodies, optional directive
        options, and a permissive unindented LaTeX continuation case used in
        third-party docstrings.
        """
        lines = text.splitlines()
        if not lines:
            return text

        output: list[str] = []
        i = 0
        while i < len(lines):
            line = lines[i]
            # Matches RST math directive lines: ".. math:: ..."
            directive_match = re.match(r"^([ \t]*)\.\.\s+math::(.*)$", line)
            if directive_match is None:
                output.append(line)
                i += 1
                continue

            inline_math = directive_match.group(2).strip()
            base_indent = self._count_indent(line)
            i += 1

            block_lines: list[str] = []
            consume_unindented_block = bool(
                inline_math and "\\begin" in inline_math
            )
            if inline_math:
                block_lines.append(inline_math)
            else:
                while i < len(lines):
                    current_line = lines[i]
                    if not current_line.strip():
                        i += 1
                        continue

                    is_option_line = self._count_indent(
                        current_line
                    ) > base_indent and current_line.strip().startswith(":")
                    if is_option_line:
                        i += 1
                        continue
                    break

                if i < len(lines):
                    next_line = lines[i]
                    consume_unindented_block = (
                        bool(next_line.strip())
                        and self._count_indent(next_line) <= base_indent
                        and next_line.lstrip().startswith("\\")
                    )

            if consume_unindented_block:
                while i < len(lines) and lines[i].strip():
                    block_lines.append(lines[i])
                    i += 1
            else:
                while i < len(lines):
                    current_line = lines[i]
                    if not current_line.strip():
                        block_lines.append("")
                        i += 1
                        continue
                    if self._count_indent(current_line) <= base_indent:
                        break
                    block_lines.append(current_line)
                    i += 1

            if not any(math_line.strip() for math_line in block_lines):
                output.append(line)
                continue

            min_indent = min(
                self._count_indent(math_line)
                for math_line in block_lines
                if math_line.strip()
            )
            dedented_lines: list[str] = []
            for math_line in block_lines:
                if not math_line:
                    dedented_lines.append("")
                    continue
                strip_chars = min(min_indent, self._count_indent(math_line))
                dedented_lines.append(math_line[strip_chars:])

            math_body = "\n".join(dedented_lines).strip("\n")
            output.extend(("$$", math_body, "$$"))

        normalized = "\n".join(output)
        if text.endswith("\n"):
            normalized += "\n"
        return normalized

    def _count_indent(self, line: str) -> int:
        # Matches leading whitespace used to compute visual indentation.
        match = re.match(r"^[ \t]*", line)
        return len(match.group(0).expandtabs(4)) if match else 0

    def _to_display_math(
        self, match: re.Match[str], *, first: bool, last: bool
    ) -> str:
        math = match[1].strip()
        if not math:
            return ""

        # Inline code splits the source into segments. A segment boundary
        # only starts or ends a line at the edge of the document.
        text = match.string
        start = text.rfind("\n", 0, match.start()) + 1
        end = text.find("\n", match.end())
        before = text[start : match.start()]
        after = text[match.end() : end if end >= 0 else None]
        if (
            (first or start > 0)
            and (last or end >= 0)
            and (before.isspace() or LIST_MARKER_PATTERN.fullmatch(before))
            and not after.strip()
            and "\n\n" not in match[1]
        ):
            # Preserve the source until list indentation and code are resolved.
            return match[0]
        return f"\n\n$$\n{math}\n$$\n\n"


class DisplayMathExtension(Extension):  # type: ignore[misc]
    """Keep display equations intact during both stages of list parsing."""

    def extendMarkdown(self, md: Markdown) -> None:
        # After indented code (80), before ordered and unordered lists (40, 30).
        md.parser.blockprocessors.register(
            MathListItemProcessor(md.parser), "math_list_item", 41
        )
        md.preprocessors.register(
            DisplayMathPreprocessor(md),
            "display_math_preproc",
            # Priority 24: runs AFTER fenced_code_block/superfences (25)
            # which stash code blocks as tokens, so we never modify
            # $$ inside code fences.
            24,
        )
